import pytest

from qualtrics import coverage, normalize


def expr(left, op, right=None, *, logic="EmbeddedField", conj=None):
    e = {"LogicType": logic, "LeftOperand": left, "Operator": op, "Type": "Expression",
         "Description": f"<span>If</span> {left} {op} {right or ''}"}
    if right is not None:
        e["RightOperand"] = right
    if logic == "Question":
        e["QuestionID"] = left.split("/")[2]
    if conj:
        e["Conjuction"] = conj
    return e


def logic(*expressions):
    return {"0": {**{str(i): e for i, e in enumerate(expressions)}, "Type": "If"}, "Type": "BooleanExpression"}


def fields(**values):
    return [{"Field": k, "Type": "Custom", "Value": v} for k, v in values.items()]


DEFINITION = {
    "SurveyID": "SV_TEST",
    "SurveyName": "Coverage",
    "Blocks": {
        "BL_a": {"Type": "Standard", "Description": "Consent", "BlockElements": [
            {"Type": "Question", "QuestionID": "QID1"}, {"Type": "Question", "QuestionID": "QID2"}]},
        "BL_b": {"Type": "Standard", "Description": "Treatment", "BlockElements": [
            {"Type": "Question", "QuestionID": "QID3"}]},
    },
    "Questions": {
        "QID1": {"QuestionText": "Agree?", "QuestionType": "MC", "Selector": "SAVR", "DataExportTag": "Agree",
                 "Choices": {"1": {"Display": "Yes"}, "2": {"Display": "No"}},
                 "QuestionJS": "Qualtrics.SurveyEngine.setEmbeddedData('jsfield', 'yes');"},
        "QID2": {"QuestionText": "Why not?", "QuestionType": "TE", "Selector": "SL", "DataExportTag": "Why",
                 "DisplayLogic": logic(expr("q://QID1/SelectableChoice/2", "Selected", logic="Question"))},
        "QID3": {"QuestionText": "Treatment", "QuestionType": "DB", "Selector": "TB", "DataExportTag": "T"},
    },
    "SurveyFlow": {"Type": "Root", "Flow": [
        {"Type": "EmbeddedData", "FlowID": "FL_1", "EmbeddedData": [
            {"Field": "pid", "Type": "Recipient"}, {"Field": "order", "Type": "Recipient"},
            {"Field": "group", "Type": "Recipient"},
            *fields(testing="True")]},
        {"Type": "Branch", "FlowID": "FL_2", "Description": "If order is empty",
         "BranchLogic": logic(expr("order", "Empty")), "Flow": [
             {"Type": "BlockRandomizer", "FlowID": "FL_3", "SubSet": 1, "EvenPresentation": True, "Flow": [
                 {"Type": "EmbeddedData", "FlowID": "FL_31", "EmbeddedData": fields(order="AB")},
                 {"Type": "EmbeddedData", "FlowID": "FL_32", "EmbeddedData": fields(order="BA")}]}]},
        {"Type": "BlockRandomizer", "FlowID": "FL_4", "SubSet": 1, "EvenPresentation": False, "Flow": [
            {"Type": "EmbeddedData", "FlowID": "FL_41", "EmbeddedData": fields(group="C")},
            {"Type": "EmbeddedData", "FlowID": "FL_42", "EmbeddedData": fields(group="T")}]},
        {"Type": "Branch", "FlowID": "FL_12", "Description": "If testing is True",
         "BranchLogic": logic(expr("testing", "EqualTo", "True")), "Flow": [
             {"Type": "EmbeddedData", "FlowID": "FL_13", "EmbeddedData": fields(group="T")}]},
        {"Type": "Block", "ID": "BL_a", "FlowID": "FL_a"},
        {"Type": "Branch", "FlowID": "FL_5", "Description": "If group is T",
         "BranchLogic": logic(expr("group", "EqualTo", "T")), "Flow": [
             {"Type": "Standard", "ID": "BL_b", "FlowID": "FL_b"}]},
        {"Type": "Branch", "FlowID": "FL_6", "Description": "If group is X",
         "BranchLogic": logic(expr("group", "EqualTo", "X")), "Flow": [
             {"Type": "EndSurvey", "FlowID": "FL_7"}]},
        {"Type": "Branch", "FlowID": "FL_8", "Description": "If ghost is 1",
         "BranchLogic": logic(expr("ghost", "EqualTo", "1")), "Flow": [
             {"Type": "WebService", "FlowID": "FL_9", "URL": "https://example.com", "Headers": [],
              "ResponseMap": [{"key": "s", "value": "score"}]}]},
        {"Type": "Branch", "FlowID": "FL_10", "Description": "If jsfield is yes or score is 2",
         "BranchLogic": logic(expr("jsfield", "EqualTo", "yes"), expr("score", "EqualTo", "2", conj="Or")),
         "Flow": []},
        {"Type": "Branch", "FlowID": "FL_11", "Description": "If pid is abc",
         "BranchLogic": logic(expr("pid", "EqualTo", "abc")), "Flow": []},
    ]},
}


@pytest.fixture
def cov():
    return coverage(normalize(DEFINITION))


def items_by_id(cov):
    return {i["id"]: i for i in cov["items"]}


def test_every_randomizer_arm_branch_outcome_and_display_outcome_is_an_item(cov):
    assert set(items_by_id(cov)) == {
        "FL_2:true", "FL_2:false", "FL_3:arm1", "FL_3:arm2", "FL_4:arm1", "FL_4:arm2",
        "FL_5:true", "FL_5:false", "FL_6:true", "FL_6:false", "FL_8:true", "FL_8:false",
        "FL_10:true", "FL_10:false", "FL_11:true", "FL_11:false", "FL_12:true", "FL_12:false",
        "QID2:shown", "QID2:hidden", "FL_7:reached", "FL_9:reached",
    }


def test_items_record_what_they_read_and_where_they_sit(cov):
    items = items_by_id(cov)
    assert items["FL_3:arm2"]["path"] == ["FL_2:true"]
    assert items["FL_3:arm2"]["sets"] == {"order": "BA"}
    assert items["FL_10:true"]["reads"] == {"fields": ["jsfield", "score"], "questions": []}
    assert items["QID2:shown"]["reads"] == {"fields": [], "questions": ["QID1"]}
    assert items["FL_5:true"]["blocks"] == ["Treatment"]
    assert items["FL_9:reached"]["path"] == ["FL_8:true"]


def test_end_of_survey_and_web_service_are_outside_effects(cov):
    outside = {i["id"] for i in cov["items"] if i.get("outside_effect")}
    assert outside == {"FL_7:reached", "FL_9:reached"}


def test_url_forces_an_arm_only_when_a_branch_around_the_randomizer_reads_the_field(cov):
    items = items_by_id(cov)
    assert items["FL_3:arm1"]["force_routes"] == [{"by": "url", "field": "order", "where": "FL_1"}]
    assert {"by": "url", "field": "group", "where": "FL_1"} not in items["FL_4:arm1"]["force_routes"]
    assert items["FL_4:arm1"]["even_presentation"] is False


def test_a_later_conditional_setter_forces_an_arm(cov):
    assert items_by_id(cov)["FL_4:arm1"]["force_routes"] == [{"by": "flow", "field": "group", "where": "FL_13"}]


def test_an_earlier_conditional_setter_does_not_force_an_arm():
    definition = {**DEFINITION, "SurveyFlow": {**DEFINITION["SurveyFlow"], "Flow": [
        n for n in DEFINITION["SurveyFlow"]["Flow"] if n["FlowID"] != "FL_12"]}}
    definition["SurveyFlow"]["Flow"].insert(1, next(n for n in DEFINITION["SurveyFlow"]["Flow"] if n["FlowID"] == "FL_12"))
    assert items_by_id(coverage(normalize(definition)))["FL_4:arm1"]["force_routes"] == []


def test_setters_cover_flow_url_randomizer_web_service_and_js(cov):
    by = {f: sorted(s["by"] for s in setters) for f, setters in cov["fields"].items()}
    assert by == {"pid": ["url"], "order": ["randomizer", "randomizer", "url"], "testing": ["flow"],
                  "group": ["flow", "randomizer", "randomizer", "url"], "score": ["web service"], "jsfield": ["js"]}


def test_warnings_flag_unset_fields_and_unassigned_values_only(cov):
    assert sorted((w["where"], w["field"], w["problem"]) for w in cov["warnings"]) == [
        ("FL_6", "group", "compared with a value it is never assigned: X"),
        ("FL_8", "ghost", "read but never set"),
    ]


def test_diff_marks_items_reading_a_changed_question():
    diff = {"blocks": {"added": [], "notes_changed": [], "pages_changed": [], "reordered": []},
            "questions": {"changed": [{"id": "QID1"}]}}
    changed = {i["id"] for i in coverage(normalize(DEFINITION), diff)["items"] if i["changed"]}
    assert changed == {"QID2:shown", "QID2:hidden"}


def test_diff_marks_items_gating_a_changed_block_and_reading_its_before_fields():
    diff = {"blocks": {"added": [], "notes_changed": ["Consent"], "pages_changed": ["Treatment"], "reordered": []},
            "questions": {"changed": []}}
    changed = {i["id"] for i in coverage(normalize(DEFINITION), diff)["items"] if i["changed"]}
    # Consent's "Before this block" steps are FL_1 to FL_13: their own items, and items reading the fields they
    # set (pid, order, testing, group), are changed. FL_5 also gates Treatment.
    assert changed == {"FL_2:true", "FL_2:false", "FL_3:arm1", "FL_3:arm2", "FL_4:arm1", "FL_4:arm2",
                       "FL_5:true", "FL_5:false", "FL_6:true", "FL_6:false", "FL_11:true", "FL_11:false",
                       "FL_12:true", "FL_12:false"}


def test_diff_marks_only_the_outcome_that_reaches_a_changed_block():
    diff = {"blocks": {"added": [], "notes_changed": [], "pages_changed": ["Treatment"], "reordered": []},
            "questions": {"changed": []}}
    changed = {i["id"] for i in coverage(normalize(DEFINITION), diff)["items"] if i["changed"]}
    assert changed == {"FL_5:true"}


def test_a_repeated_problem_in_one_condition_is_warned_once():
    definition = {**DEFINITION, "SurveyFlow": {**DEFINITION["SurveyFlow"], "Flow": [
        {**n, "BranchLogic": logic(expr("ghost", "EqualTo", "1"), expr("ghost", "EqualTo", "2", conj="Or"))}
        if n["FlowID"] == "FL_8" else n for n in DEFINITION["SurveyFlow"]["Flow"]]}}
    assert [w["where"] for w in coverage(normalize(definition))["warnings"]].count("FL_8") == 1


def test_a_later_unconditional_setter_does_not_force_an_arm():
    unconditional = {"Type": "EmbeddedData", "FlowID": "FL_13", "EmbeddedData": fields(group="T")}
    definition = {**DEFINITION, "SurveyFlow": {**DEFINITION["SurveyFlow"], "Flow": [
        unconditional if n["FlowID"] == "FL_12" else n for n in DEFINITION["SurveyFlow"]["Flow"]]}}
    assert items_by_id(coverage(normalize(definition)))["FL_4:arm1"]["force_routes"] == []
