"""Read-only access to a live Qualtrics survey (this script never writes).

  qualtrics.py dump SURVEY_ID              normalized snapshot of the survey (JSON)
  qualtrics.py compare INSTRUMENT DUMP     mismatches between an instrument and a dump (JSON)
  qualtrics.py coverage DUMP [--diff DIFF] what browser walks must reach, and conditions that can never be true (JSON)

Credentials come from the environment: `source scripts/load_env.sh <account>` first.
"""

import argparse
import html
import json
import re
import sys
import subprocess
from pathlib import Path

from instrument import image_width, parse

RE_TAG = re.compile(r"<[^>]+>")
RE_LINE_BREAK = re.compile(r"<br\s*/?>|</p>|</div>", re.IGNORECASE)
RE_FIELD_PIPE = re.compile(r"\$\{e://Field/([^}]+)\}")
RE_MD_STRONG = re.compile(r"(\*\*|__)(.+?)\1")
RE_MD_EM = re.compile(r"(?<!\w)([*_])(\S(?:.*?\S)?)\1(?!\w)")
RE_MD_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!$])")
RE_IMG_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
RE_IMG_ID = re.compile(r"IM=(IM_\w+)")
RE_STYLE_PX = r"(?<![-\w]){}\s*:\s*(\d+)px"
RE_ATTR = r'\b{}="(\d+)"'
RE_ANCHOR = re.compile(r'<a\b[^>]*?\bhref="([^"]*)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
RE_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)|<(https?://[^>\s]+)>")
RE_HTML_TOKEN = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)([^>]*)>|([^<]+)")
BOLD_TAGS = {"strong", "b", "h1", "h2", "h3", "h4", "h5", "h6"}
ITALIC_TAGS = {"em", "i"}
BREAK_TAGS = {"br", "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6"}
VOID_TAGS = {"br", "img", "hr", "input", "meta", "link"}
HELPER_TYPES = {"Timing", "Meta"}


def fetch(survey_id: str) -> dict:
    from qualtrics_api import call
    return call("GET", f"/survey-definitions/{survey_id}")


def clean_html(text) -> str:
    text = "" if text is None else str(text)  # choice labels can be numbers, e.g. years
    text = RE_TAG.sub("", RE_LINE_BREAK.sub("\n", text))
    text = RE_FIELD_PIPE.sub(r"[\1]", html.unescape(text).replace("\xa0", " "))
    lines = (re.sub(r"\s+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def image_tags(html_text: str) -> list[dict]:
    """Each <img>: graphic id, displayed size (style wins over attributes) and solid-border width."""
    out = []
    for tag in RE_IMG_TAG.findall(html_text or ""):
        def size(name):
            m = re.search(RE_STYLE_PX.format(name), tag) or re.search(RE_ATTR.format(name), tag)
            return int(m.group(1)) if m else None
        border = re.search(r"border-width\s*:\s*(\d+)px", tag)
        solid = re.search(r"border-style\s*:\s*solid", tag)
        im = RE_IMG_ID.search(tag)
        out.append({"im": im.group(1) if im else None, "width": size("width"), "height": size("height"),
                    "border_px": int(border.group(1)) if border and solid else 0})
    return out


def group_runs(segments) -> list[str]:
    """Runs of styled text from (text, styled) segments, None marking a line break.
    Styled pieces separated only by whitespace join into one run; a line break ends a run."""
    runs, current, gap = [], [], ""
    for seg in segments:
        if seg is None:
            if current:
                runs.append("".join(current))
            current, gap = [], ""
            continue
        text, styled = seg
        if styled:
            current.append(gap + text if current else text)
            gap = ""
        elif current and not text.strip():
            gap += text
        elif current:
            runs.append("".join(current))
            current, gap = [], ""
    if current:
        runs.append("".join(current))
    return [r for r in (re.sub(r"\s+", " ", r).strip() for r in runs) if r]


def html_runs(fragments: list, style: str) -> list[str]:
    """Bold or italic runs of visible text, from tags (headings count as bold) and font-weight/font-style."""
    tags, css = (BOLD_TAGS, r"font-weight\s*:\s*(bold|[6-9]00)") if style == "bold" \
        else (ITALIC_TAGS, r"font-style\s*:\s*italic")
    segments = []
    for fragment in fragments:
        stack = []
        for close, name, attrs, text in RE_HTML_TOKEN.findall(str(fragment or "")):
            name = name.lower()
            if text:
                text = RE_FIELD_PIPE.sub(r"[\1]", html.unescape(text).replace("\xa0", " "))
                for i, line in enumerate(text.split("\n")):
                    if i:
                        segments.append(None)
                    segments.append((line, any(stack)))
                continue
            if name in BREAK_TAGS:
                segments.append(None)
            if name in VOID_TAGS or attrs.rstrip().endswith("/"):
                continue
            if close:
                if stack:
                    stack.pop()
            else:
                stack.append(name in tags or bool(re.search(css, attrs, re.IGNORECASE)))
        segments.append(None)
    return group_runs(segments)


def markdown_runs(fragments: list[str], style: str) -> list[str]:
    segments = []
    for fragment in fragments:
        for line in fragment.split("\n"):
            line = RE_MD_ESCAPE.sub(r"\1", RE_MD_LINK.sub(lambda m: m[1] or m[3], line)).replace("`", "")
            if style == "bold":
                pattern, inner = RE_MD_STRONG, line
            else:
                pattern, inner = RE_MD_EM, RE_MD_STRONG.sub(r"\2", line)
            pos = 0
            for m in pattern.finditer(inner):
                segments.append((inner[pos:m.start()], False))
                segments.append((m.group(2) if style == "italic" else RE_MD_EM.sub(r"\2", m.group(2)), True))
                pos = m.end()
            segments.append((inner[pos:], False))
            segments.append(None)
    return group_runs(segments)


def html_links(fragments: list) -> list[list[str]]:
    return [[clean_html(label), html.unescape(href)]
            for fragment in fragments for href, label in RE_ANCHOR.findall(str(fragment or ""))]


def markdown_links(fragments: list[str]) -> list[list[str]]:
    """`[text](url)` and `<url>` links, in order."""
    return [[clean_markdown(m[1]), m[2]] if m[1] else [m[3], m[3]]
            for fragment in fragments for m in RE_MD_LINK.finditer(fragment)]


def clean_markdown(text: str) -> str:
    text = RE_MD_LINK.sub(lambda m: m[1] or m[3], text)
    text = RE_MD_EM.sub(r"\2", RE_MD_STRONG.sub(r"\2", text))
    text = RE_MD_ESCAPE.sub(r"\1", text)
    return "\n".join(line.strip() for line in text.split("\n") if line.strip())


def flow_block_ids(nodes: list) -> list[str]:
    ids = []
    for node in nodes:
        if node.get("Type") in ("Block", "Standard") and node.get("ID"):
            ids.append(node["ID"])
        ids.extend(flow_block_ids(node.get("Flow", [])))
    return ids


def redact_web_service_headers(node):
    """Web-service headers can hold live credentials; never write them to a dump."""
    if isinstance(node, dict):
        out = {k: redact_web_service_headers(v) for k, v in node.items()}
        if node.get("Type") == "WebService" and isinstance(node.get("Headers"), list):
            out["Headers"] = [{**h, "value": "[redacted]"} for h in node["Headers"]]
        return out
    if isinstance(node, list):
        return [redact_web_service_headers(x) for x in node]
    return node


def normalize(definition: dict) -> dict:
    blocks_raw = definition["Blocks"]
    flow = redact_web_service_headers(definition["SurveyFlow"])
    blocks, questions = [], {}
    for block_id in dict.fromkeys(flow_block_ids(flow.get("Flow", []))):
        block = blocks_raw[block_id]
        if block.get("Type") == "Trash":
            continue
        pages = [[]]
        for element in block.get("BlockElements", []):
            if element["Type"] == "Question":
                pages[-1].append(element["QuestionID"])
            elif element["Type"] in ("Page Break", "PageBreak"):
                pages.append([])
        blocks.append({"id": block_id, "name": block["Description"], "pages": [p for p in pages if p]})
        for qid in (q for p in pages for q in p):
            q = definition["Questions"][qid]
            choice_order = q.get("ChoiceOrder") or list(q.get("Choices") or {})
            questions[qid] = {
                "block": block["Description"],
                "type": f"{q['QuestionType']}/{q.get('Selector')}",
                "export_tag": q.get("DataExportTag"),
                "text": clean_html(q.get("QuestionText", "")),
                "choices": [clean_html(q["Choices"][str(c)]["Display"]) for c in choice_order],
                "answers": [clean_html(a["Display"]) for a in (q.get("Answers") or {}).values()],
                "display_logic": q.get("DisplayLogic"),
                "validation": q.get("Validation"),
                "images": image_tags(q.get("QuestionText") or "")
                          + [t for c in (q.get("Choices") or {}).values()
                             for t in image_tags(str(c.get("Display") or ""))],
                "js": (q.get("QuestionJS") or "").strip() or None,
                "links": html_links([q.get("QuestionText")]
                                    + [c.get("Display") for c in (q.get("Choices") or {}).values()]),
                "bold": html_runs([q.get("QuestionText")] + [q["Choices"][str(c)]["Display"] for c in choice_order], "bold"),
                "italic": html_runs([q.get("QuestionText")] + [q["Choices"][str(c)]["Display"] for c in choice_order], "italic"),
            }
    embedded = [f["Field"] for node in flow.get("Flow", []) if node.get("Type") == "EmbeddedData"
                for f in node.get("EmbeddedData", [])]
    return {"survey_id": definition.get("SurveyID"), "name": definition.get("SurveyName"),
            "blocks": blocks, "questions": questions, "embedded_data": embedded, "flow": flow}


def compare(instrument: dict, dump: dict, pixels: dict | None = None) -> list[dict]:
    """`pixels` maps graphic id -> (width, height) of the image file, to check stretching and upscaling."""
    mismatches = []

    def report(qid, field, expected, found):
        mismatches.append({"qid": qid, "field": field, "instrument": expected, "survey": found})

    # Page timers and metadata questions may be left out of the instrument
    listed = {q["id"] for q in instrument["questions"]}
    helpers = {qid for qid, q in dump["questions"].items()
               if q["type"].split("/")[0] in HELPER_TYPES and qid not in listed}

    def visible_pages(block: dict) -> list[list[str]]:
        pages = ([qid for qid in page if qid not in helpers] for page in block["pages"])
        return [page for page in pages if page]

    survey_blocks = {b["name"]: b for b in dump["blocks"]}
    instrument_order = [b["name"] for b in instrument["blocks"]]
    if instrument_order != [b["name"] for b in dump["blocks"]]:
        report("survey", "block_order", instrument_order, [b["name"] for b in dump["blocks"]])
    for block in instrument["blocks"]:
        survey_block = survey_blocks.get(block["name"])
        found = visible_pages(survey_block) if survey_block else None
        if block["pages"] != found:
            report(block["name"], "pages", block["pages"], found)

    timers = instrument["page_timers"]
    if timers == "undeclared":
        report("survey", "page_timers", "undeclared", None)
    else:
        for block in dump["blocks"]:
            found = [any(dump["questions"][qid]["type"].startswith("Timing/") for qid in page)
                     for page in block["pages"]]
            timed = timers is not None and block["name"] not in timers["except"]
            if found != [timed] * len(found):
                report(block["name"], "page_timers", [timed] * len(found), found)

    seen = set()
    for q in instrument["questions"]:
        if q["id"] == "NEW":
            report(q["key"], "not_implemented", q["settings"], None)
            continue
        seen.add(q["id"])
        live = dump["questions"].get(q["id"])
        if live is None:
            report(q["id"], "missing_in_survey", q["settings"], None)
            continue
        if q["label"] != live["export_tag"]:
            report(q["id"], "label", q["label"], live["export_tag"])
        if q["block"] != live["block"]:
            report(q["id"], "block", q["block"], live["block"])
        if clean_markdown(q["text"]) != live["text"]:
            report(q["id"], "text", clean_markdown(q["text"]), live["text"])
        choices = [clean_markdown(c["text"]) for c in q["choices"]]
        if choices != live["choices"]:
            report(q["id"], "choices", choices, live["choices"])
        links = markdown_links([q["text"]] + [c["text"] for c in q["choices"]])
        if links != live["links"]:
            report(q["id"], "links", links, live["links"])
        for style in ("bold", "italic"):
            runs = markdown_runs([q["text"]] + [c["text"] for c in q["choices"]], style)
            if runs != live[style]:
                report(q["id"], style, runs, live[style])
        if len(q["images"]) != len(live["images"]):
            report(q["id"], "images", q["images"], len(live["images"]))
        else:
            border = instrument["images"]["border"] if instrument["images"] else None
            for name, tag in zip(q["images"], live["images"]):
                want_border = border["px"] if border and name not in border["except"] else 0
                if image_width(name) != tag["width"]:
                    report(q["id"], "image_width", name, tag["width"])
                if want_border != tag["border_px"]:
                    report(q["id"], "image_border", f"{name}: {want_border}px", f"{tag['border_px']}px")
                if pixels and tag["im"] in pixels:
                    pw, ph = pixels[tag["im"]]
                    if tag["width"] > pw:
                        report(q["id"], "image_upscaled", f"{name}: file is {pw}px wide", tag["width"])
                    elif tag["height"] is None or abs(tag["height"] - tag["width"] * ph / pw) > 2:  # Qualtrics rounds heights loosely
                        report(q["id"], "image_stretched", f"{name}: height {round(tag['width'] * ph / pw)}",
                               tag["height"])
    for qid in dump["questions"]:
        if qid not in seen and qid not in helpers:
            report(qid, "missing_in_instrument", None, dump["questions"][qid]["text"])
    return mismatches


RE_SET_EMBEDDED = re.compile(r"setEmbeddedData\(\s*['\"]([^'\"]+)['\"]")
OUTSIDE_EFFECTS = {"EndSurvey": "end of survey", "WebService": "web service"}
VALUE_OPERATORS = {"EqualTo", "NotEqualTo"}


def logic_expressions(logic: dict | None) -> list[dict]:
    return [e for group in (logic or {}).values() if isinstance(group, dict)
            for e in group.values() if isinstance(e, dict) and "LogicType" in e]


def logic_reads(logic: dict) -> dict:
    exprs = logic_expressions(logic)
    return {"fields": list(dict.fromkeys(e["LeftOperand"] for e in exprs if e["LogicType"] == "EmbeddedField")),
            "questions": list(dict.fromkeys(e["QuestionID"] for e in exprs if e["LogicType"] == "Question"))}


def logic_text(logic: dict) -> str:
    return " ".join(clean_html(e["Description"]) for e in logic_expressions(logic))


def coverage(dump: dict, diff: dict | None = None) -> dict:
    """Everything a walk can reach or miss: each randomizer arm, each branch and display-logic outcome,
    each outside-effect step; who sets each embedded field; and conditions that can never come true."""
    block_names = {b["id"]: b["name"] for b in dump["blocks"]}
    items, setters, before, pending = [], {}, {}, []
    seq = {}  # flow order: FlowID or block name -> position, so a setter can be placed before or after a randomizer

    def blocks_under(nodes: list) -> list[str]:
        return [block_names[i] for i in dict.fromkeys(flow_block_ids(nodes)) if i in block_names]

    def visit(nodes: list, path: list[str], arm: str | None):
        for node in nodes:
            kind, fid = node.get("Type"), node.get("FlowID")
            if kind in ("Block", "Standard"):
                if node.get("ID") in block_names:
                    name = block_names[node["ID"]]
                    seq.setdefault(name, len(seq))
                    before.setdefault(name, []).extend(pending)
                    pending.clear()
                continue
            seq[fid] = len(seq)
            pending.append(fid)
            if kind == "EmbeddedData":
                for f in node["EmbeddedData"]:
                    if f.get("Type") == "Recipient" and not f.get("Value"):
                        setter = {"by": "url", "where": fid, "seq": seq[fid]}
                    else:
                        setter = {"by": "randomizer" if arm else "flow", "where": arm or fid,
                                  "value": f.get("Value"), "under": path, "seq": seq[fid]}
                    setters.setdefault(f["Field"], []).append(setter)
            elif kind == "Branch":
                reads, text = logic_reads(node["BranchLogic"]), logic_text(node["BranchLogic"])
                for outcome in ("true", "false"):
                    items.append({"id": f"{fid}:{outcome}", "kind": "branch", "where": fid,
                                  "label": clean_html(node.get("Description")), "condition": text, "reads": reads,
                                  "blocks": blocks_under(node.get("Flow", [])) if outcome == "true" else [],
                                  "path": path})
                visit(node.get("Flow", []), path + [f"{fid}:true"], arm)
            elif kind == "BlockRandomizer":
                for n, child in enumerate(node["Flow"], 1):
                    arm_id = f"{fid}:arm{n}"
                    items.append({"id": arm_id, "kind": "randomizer arm", "where": fid,
                                  "subset": node.get("SubSet"), "even_presentation": node.get("EvenPresentation"),
                                  "arms": len(node["Flow"]),
                                  "sets": {f["Field"]: f.get("Value") for f in child.get("EmbeddedData", [])},
                                  "blocks": blocks_under([child]), "path": path})
                    visit([child], path + [arm_id], arm_id)
            elif kind in OUTSIDE_EFFECTS:
                items.append({"id": f"{fid}:reached", "kind": OUTSIDE_EFFECTS[kind], "where": fid,
                              "outside_effect": True, "path": path})
                for m in node.get("ResponseMap") or []:
                    setters.setdefault(m["value"], []).append({"by": "web service", "where": fid, "seq": seq[fid]})
            else:
                visit(node.get("Flow", []), path, arm)

    visit(dump["flow"].get("Flow", []), [], None)

    for qid, q in dump["questions"].items():
        for field in RE_SET_EMBEDDED.findall(q["js"] or ""):
            setters.setdefault(field, []).append({"by": "js", "where": qid, "seq": seq[q["block"]]})
        if q["display_logic"]:
            reads, text = logic_reads(q["display_logic"]), logic_text(q["display_logic"])
            for outcome in ("shown", "hidden"):
                items.append({"id": f"{qid}:{outcome}", "kind": "display logic", "where": qid,
                              "block": q["block"], "condition": text, "reads": reads})

    # An arm can be forced by a URL field only when a branch around the randomizer reads that field (e.g. "If
    # order is empty"), and by a flow or JavaScript setter only when it runs later and depends on something.
    by_id = {i["id"]: i for i in items}
    for item in items:
        if item["kind"] == "randomizer arm":
            guards = {f for p in item["path"] if by_id[p]["kind"] == "branch" for f in by_id[p]["reads"]["fields"]}
            item["force_routes"] = [
                {"by": s["by"], "field": field, "where": s["where"]}
                for field in item["sets"] for s in setters.get(field, [])
                if (s["by"] == "url" and field in guards)
                or (s["seq"] > seq[item["where"]] and (s["by"] == "js" or (s["by"] == "flow" and s["under"])))]

    warnings = {}
    logic_of = {fid: n["BranchLogic"] for fid, n in flow_nodes(dump["flow"]) if n.get("Type") == "Branch"}
    logic_of.update({qid: q["display_logic"] for qid, q in dump["questions"].items() if q["display_logic"]})
    for where in dict.fromkeys(i["where"] for i in items if i["kind"] in ("branch", "display logic")):
        for e in logic_expressions(logic_of[where]):
            if e["LogicType"] != "EmbeddedField":
                continue
            field, found = e["LeftOperand"], setters.get(e["LeftOperand"], [])
            # Values are known only when every setter assigns a literal; a URL declaration alone says nothing.
            values = {s["value"] for s in found if s["by"] in ("flow", "randomizer")}
            unknown = any(s["by"] in ("js", "web service") or "${" in str(s.get("value")) for s in found)
            if not found:
                problem = "read but never set"
            elif e["Operator"] in VALUE_OPERATORS and values and not unknown and e.get("RightOperand") not in values:
                problem = f"compared with a value it is never assigned: {e.get('RightOperand')}"
            else:
                continue
            warnings[(where, field, problem)] = {"where": where, "field": field, "problem": problem}

    changed = changed_items(items, setters, before, dump, diff) if diff else set()
    for item in items:
        item["changed"] = item["id"] in changed
    fields = {f: [{k: v for k, v in s.items() if k != "seq"} for s in found] for f, found in setters.items()}
    return {"items": items, "fields": fields, "warnings": list(warnings.values())}


def flow_nodes(node: dict):
    for child in node.get("Flow", []):
        yield child.get("FlowID"), child
        yield from flow_nodes(child)


def changed_items(items: list, setters: dict, before: dict, dump: dict, diff: dict) -> set[str]:
    """Items a walk must reach to exercise the diff: those reading a changed question, gating a changed block,
    or belonging to or reading fields set by a new or changed block's "Before this block" steps."""
    blocks, questions = diff["blocks"], {q["id"] for q in diff["questions"]["changed"]}
    changed_blocks = (set(blocks["added"]) | set(blocks["notes_changed"]) | set(blocks["pages_changed"])
                      | set(blocks["reordered"]) | {dump["questions"][q]["block"] for q in questions})
    steps = {fid for name in set(blocks["added"]) | set(blocks["notes_changed"]) for fid in before.get(name, [])}
    step_fields = {f for f, found in setters.items()
                   for s in found if s["where"] in steps or s["where"].split(":")[0] in steps}
    return {i["id"] for i in items
            if i["where"] in questions or i["where"] in steps
            or set(i.get("reads", {}).get("questions", [])) & questions
            or set(i.get("reads", {}).get("fields", [])) & step_fields
            or set(i.get("blocks", [])) & changed_blocks}


def fetch_pixels(dump: dict) -> dict:
    from images import image_size
    from qualtrics_api import graphic_base
    base = graphic_base()
    ids = {t["im"] for q in dump["questions"].values() for t in q["images"] if t["im"]}
    return {im: image_size(subprocess.run(["curl", "-sS", "--fail", base + im], capture_output=True, check=True).stdout)
            for im in sorted(ids)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("dump").add_argument("survey_id")
    p_compare = sub.add_parser("compare")
    p_compare.add_argument("instrument", type=Path)
    p_compare.add_argument("dump", type=Path)
    p_compare.add_argument("--pixels", action="store_true",
                           help="download each graphic and check it is neither stretched nor upscaled")
    p_coverage = sub.add_parser("coverage")
    p_coverage.add_argument("dump", type=Path)
    p_coverage.add_argument("--diff", type=Path, help="instrument.py diff output; marks the items the diff touches")
    args = parser.parse_args()

    if args.command == "dump":
        out = normalize(fetch(args.survey_id))
    elif args.command == "coverage":
        out = coverage(json.loads(args.dump.read_text()), json.loads(args.diff.read_text()) if args.diff else None)
    else:
        dump = json.loads(args.dump.read_text())
        pixels = fetch_pixels(dump) if args.pixels else None
        out = compare(parse(args.instrument.read_text()), dump, pixels)
    json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
