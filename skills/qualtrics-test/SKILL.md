---
name: qualtrics-test
description: Use to check that a Qualtrics survey matches its instrument_vN.md — after qualtrics-implement builds a version, or to reconcile a legacy instrument (v0) with the survey that is already live. Compares the survey through the API, then walks it in a browser at a chosen effort (about 10, 30 or 100 walks) to reach every randomizer arm and branch, cover what the API can't show, and probe edge cases. Never changes the survey; the walks record test responses.
---

# Test a survey against its instrument

Parts 1 and 2 only read, through the REST API. Part 3 walks the survey in a browser, as many times as the chosen effort allows: first what changed, then coverage-guided fuzzing until every randomizer arm and branch outcome has been reached. Nothing here changes the survey; the walks record test responses, which the report lists for deletion.

## Inputs
- `instrument_vN.md`.
- The Qualtrics account: its name in the secrets file, e.g. `mit` (see the README, "Setup").
- The survey ID.
- For Part 3: how the walks reach the survey (see below), the effort level (asked at the start of Part 3), and whether walks may pass flow steps with outside effects (web-service calls, end-of-survey redirects), and with which test values.

## 1. Structural check (script, by QID)
```bash
source ${CLAUDE_PLUGIN_ROOT}/scripts/load_env.sh <account>
S=${CLAUDE_PLUGIN_ROOT}/scripts
mkdir -p .qualtrics
python3 $S/qualtrics.py dump <SURVEY_ID> > .qualtrics/test.json
python3 $S/qualtrics.py compare instrument_vN.md .qualtrics/test.json [--pixels]
```
This reports block order, page breaks, block membership, labels (data export tags), link text and targets, page timers against the `Page timers:` line, visible text, choices, images (count, each one's width against the `_w` in its file name, and its border against the `Images:` line and its exceptions; with `--pixels`, also that no image is stretched or upscaled), `NEW` questions not yet built, and questions missing on either side. Which file a graphic came from can't be checked.

Text is compared after removing HTML and Markdown formatting; bold and italic are compared separately, as the runs of styled text (`bold` and `italic` mismatches: headings count as bold, runs separated only by spaces merge, a line break ends a run). A text mismatch can therefore be a formatting-only difference, e.g. a line break or spacing. Say so when that's all it is.

## 2. Logic check (you)
For each question, choice, and block with code notes, and for the setup block, find what the notes describe in the dump. The dump's `display_logic`, `validation`, and `flow` hold DisplayLogic, skip logic, randomization, embedded data, branches, web-service calls, and end-of-survey. Each question's JavaScript is in `js`; read it, because it often holds logic (fields set in JavaScript, answer checks, hidden buttons). The question type is in the dump's `type`. Web-service headers are redacted in the dump; never copy them anywhere. Classify each note:
- **matches**;
- **mismatch:** say what the survey does instead;
- **can't verify through the API:** e.g. JavaScript behaviour or appearance.

## 3. Browser walks
Walk the survey to reach every randomization condition and branch, to cover everything the API can't verify, and to probe edge cases.

**Set the effort first.** Ask the user (AskUserQuestion) how many walks to run:
- **Medium, about 30 walks** (recommended; the default);
- **High, about 100 walks**;
- **Low, about 10 walks**.

Ask in the same prompt whether walks may pass flow steps with outside effects, and with which test values.

**Build the coverage list.**
```bash
python3 $S/qualtrics.py coverage .qualtrics/test.json --diff .qualtrics/vN/diff.json > .qualtrics/coverage.json
```
- Use the `diff.json` that `qualtrics-implement` saved for this version. Leave out `--diff` when reconciling v0, or when there's no previous version.
- `items` holds:
  - every randomizer arm;
  - both outcomes of every branch and every question's display logic;
  - every end of survey and web service (`outside_effect`).

  Each item has `reads` (fields and QIDs), `path` (the items that must hold for it to run) and `blocks` (what it shows). `changed` marks the items the diff touches.
- `fields` lists everything that sets each embedded field: `url`, `flow`, `randomizer`, `web service` or `js`.
- A randomizer arm's `force_routes` lists how a walk can force that arm:
  - a URL parameter, when a branch around the randomizer reads the field;
  - a later conditional flow step, such as a testing block's arm choice;
  - JavaScript.

  An empty list means only chance reaches the arm. A route whose `path` passes a warned condition is unusable.

  Forcing an arm doesn't test the randomizer. When a force route overrides the draw later in the flow (a testing block), the randomizer still runs first, so read the fields the override leaves untouched (e.g. an `assign_number` set next to the group) at the end of every forced walk, and report the randomizer's own draws alongside the forced arms. If the override leaves no such field, run a few unforced walks for that randomizer.
- `warnings` lists conditions that can never be true: a field read but never set, or a value never assigned. Each one is a finding for the report, or a sign the survey is in a state you need to know about, e.g. testing mode off.

Add the items only you can list: Part 2's **can't verify through the API** notes, every page with piped text, every image, and every question with JavaScript.

**Spend the walks in this order:**
1. **What changed.** Cover every `changed` item, every changed question, and every page of a new or changed block. If this alone needs more walks than the effort allows, say so and ask before running.
2. **Coverage-guided fuzzing, for the rest of the budget.** Give each walk a seed and random valid answers.
   - Until every remaining item has been reached once, also force one or more unreached items in each walk: an arm through its force route, a device or OS through the user agent, a branch through the answers it reads.
   - Arms reachable only by chance count as reached when observed. With `even_presentation` true, Qualtrics serves the arm used least so far, so n arms take about n walks. Without it, they take about n × (1 + 1/2 + … + 1/n): 4 arms ≈ 8 walks, 24 arms ≈ 90.
   - Once everything has been reached, the remaining walks are purely random and mix in edge cases:
     - sliders at the minimum, at the maximum, and left untouched;
     - optional answers left empty;
     - the longest text a box allows, and non-ASCII text;
     - Back, and reloading or resuming mid-survey;
     - an invalid answer, then a valid one;
     - phone user agents;
     - unexpected URL parameters.

**Show the plan before running,** as a table: walk → tier, seed, forced values, device or OS, answers that matter, target items. Say how many items the budget leaves unreached.

**Run the walks through subagents.** Dispatch Agent subagents (`model: "opus"`), each with a few walks: their rows of the plan, the checks below, and the safety rules.
- **Parallel runs use the built-in browser** (`mcp__Claude_Browser__*`). Open the pane yourself before dispatching, since `tabs_create` fails while it is closed. Each subagent then makes its own tab with `tabs_create` and passes that `tabId` on every call. Each subagent sees only its own tabs.
- **Playwright** (`mcp__plugin_playwright_playwright__*`) shares one browser and one current tab across all agents, so only one subagent may use it at a time.
- **Tabs in the built-in browser share cookies.** Before the first parallel batch on a survey, run two walks side by side, each with `Q_NewSession=1`, and confirm each keeps its own answers for a few pages. If they mix, run the walks one after another.

Each subagent returns, per walk:
- the pages seen, in order (QIDs);
- the items reached;
- the embedded data at the end, read in the page with `Qualtrics.SurveyEngine.getEmbeddedData(<field>)` for each field the path depends on;
- the response or session ID;
- every deviation, with a screenshot saved to `.qualtrics/walks/<walk>/`.

Screenshot deviations only. Re-run each failing walk once with the same seed, to tell real failures from flaky ones, before reporting it.

**On every page, check:**
- the page that the instrument says should come next is the one that appears;
- no raw `${…}` and no empty piped value (e.g. `, , and`);
- each image loads (`naturalWidth > 0`) at its `_w` width, with the setup's border;
- no console errors;
- any JavaScript behaviour the notes describe (buttons, answer checks, fields set).

At the end of each walk, check that the embedded data matches the path: the forced or observed arm, and the fields the branches on that path set.

**Safety:**
- Start every walk in a fresh session (`Q_NewSession=1`, or a new browser context). The survey's preview link (`https://<brand>.<dc>.qualtrics.com/jfe/preview/<SURVEY_ID>?Q_CHL=preview&Q_NewSession=1`) may need the user's Qualtrics sign-in in the browser. The public link (`…/jfe/form/<SURVEY_ID>`) records real responses.
- Stop before a flow step with outside effects (a web-service call, an end-of-survey redirect to a recruitment site) unless the user allowed it, with the test values they gave. Those steps run on the server as soon as the flow reaches them, not when a page loads.
- Never change the survey to make a walk possible. List what couldn't be reached and why.

## 4. Handoff check (when the instrument has a `Workflow` line)
Qualtrics workflows can't be read through the API, so test the handoff end to end:
1. `instrument.py handoff S1.md S2.md` must print `[]`.
2. Walk Survey 1 to the end with a fresh test ID, and keep its embedded data.
3. Poll the contact list (`GET /directories/<POOL>/mailinglists/<CG>/contacts?includeEmbedded=true`, all pages) until the contact with that external data reference appears; allow 15 minutes.
4. Compare every `Workflow fields:` target with the walk's source value. A missing field means the workflow's mapping lacks it.
5. Walk Survey 2 with the same ID once the authenticator accepts it (a new contact can take a few minutes), checking the pages that depend on the loaded fields.

The walks create a test contact and responses; list them in the report for deletion.

## Report
- **Coverage table:** item → tier → walk → pass, fail, or unreached (`budget`, `no force route` or `can't be true`, as `warnings` shows). Give arms reached only by chance with how many walks hit each.
- **Warnings** from `coverage`, each marked as a finding or explained.
- **Test responses created:** how many, and on which link, so they can be deleted.
- **Cost:** walks run, and the tokens they used, so the user can calibrate the effort levels.
- A table of mismatches: where (block, QID), the field, what the instrument says, what the survey has, and the suggested fix.
- Logic notes you couldn't verify.
- A count of everything that matched.

Where the fix goes:
- **Testing a build:** the fix goes into the survey. On request, make it through the `qualtrics-implement` procedure on the version's own survey.
- **Reconciling a live survey with its legacy instrument (v0):** the fix goes into the Markdown, because v0 has to describe the survey as it actually is.
