# The oracle (automatic grader, DECISIONS.md section 8): grades a draft against a task's answer key.
import pytest

from eval.oracle import AnswerKey, grade
from src.catalog import TOOLS
from src.schema import WorkflowDraft, specs_from_tools

CATALOG = specs_from_tools(TOOLS)


def tool(node_id, name, join=None):
    node = {"id": node_id, "kind": "tool", "tool": name,
            "args": [{"name": p, "value": "[]" if t == "array" else "x"} for p, t in CATALOG[name].params.items()]}
    if join:
        node["join"] = join
    return node


def node(node_id, kind, join=None):
    n = {"id": node_id, "kind": kind}
    if kind in ("llm", "human"):
        n["task"] = f"Do {node_id}"
    if join:
        n["join"] = join
    return n


def draft(nodes, edges):
    end = {"id": "end", "kind": "end"}
    if sum(e[1] == "end" for e in edges) > 1:
        end["join"] = "any"
    return WorkflowDraft.model_validate({
        "name": "t", "nodes": [{"id": "start", "kind": "start"}, *nodes, end],
        "edges": [{"source": e[0], "target": e[1], **({"condition": e[2]} if len(e) > 2 else {})}
                  for e in edges]})


def key(**kw):
    return AnswerKey.from_dict(kw)


APPROVE_THEN_SEND = draft(
    [tool("read", "sheets_read"), node("approve", "human"), tool("send", "gmail_send")],
    [("start", "read"), ("read", "approve"), ("approve", "send"), ("send", "end")])

SEND_THEN_APPROVE = draft(
    [tool("read", "sheets_read"), tool("send", "gmail_send"), node("approve", "human")],
    [("start", "read"), ("read", "send"), ("send", "approve"), ("approve", "end")])


# ---------- tools and order ----------

def test_correct_linear_workflow():
    g = grade(APPROVE_THEN_SEND, key(every_run=["sheets_read", "gmail_send"], needs=["human"],
                                     order=[["human", "gmail_send"], ["sheets_read", "gmail_send"]]), CATALOG)
    assert g.correct is True and g.reasons == [] and g.runs_finished == 1


def test_wrong_order():
    g = grade(SEND_THEN_APPROVE, key(order=[["human", "gmail_send"]]), CATALOG)
    assert g.correct is False and g.reasons == ["gmail_send can run before human"]


def test_forbidden_and_missing_tools():
    g = grade(APPROVE_THEN_SEND, key(must_use=["calendar_create"], must_not_use=["gmail_send"]), CATALOG)
    assert g.reasons == ["uses gmail_send, which the task does not ask for",
                         "calendar_create is never used on any finished run"]


def test_no_draft_and_bad_format_are_wrong():
    assert grade(None, key(), CATALOG).reasons == ["no workflow was produced"]
    no_end_path = WorkflowDraft.model_validate({"name": "t", "nodes": [{"id": "start", "kind": "start"}],
                                                "edges": []})
    assert grade(no_end_path, key(), CATALOG).reasons[0].startswith("not a valid workflow")


# ---------- choice ----------

CHOICE = draft(
    [tool("list", "calendar_list"), node("free", "router"), tool("create", "calendar_create"),
     tool("send", "gmail_send")],
    [("start", "list"), ("list", "free"), ("free", "create", "free"), ("free", "send", "busy"),
     ("create", "end"), ("send", "end")])


def test_choice_every_run_and_not_together():
    k = key(must_use=["calendar_create", "gmail_send"], every_run=["calendar_list"],
            not_together=[["calendar_create", "gmail_send"]], needs=["choice"])
    g = grade(CHOICE, k, CATALOG)
    assert g.correct is True and g.runs_finished == 2


def test_tool_on_one_branch_is_skipped_on_some_run():
    g = grade(CHOICE, key(every_run=["gmail_send"]), CATALOG)
    assert g.reasons == ["gmail_send is skipped on some run"]


def test_missing_shape():
    assert grade(APPROVE_THEN_SEND, key(needs=["choice", "loop"]), CATALOG).reasons == ["has no choice",
                                                                                       "has no loop"]
    assert grade(CHOICE, key(needs=["human"]), CATALOG).reasons == ["has no human step"]


# ---------- parallel ----------

def parallel(join):
    return draft(
        [node("fork", "llm"), tool("cal", "calendar_list"), tool("mail", "gmail_search"),
         tool("send", "gmail_send", join=join)],
        [("start", "fork"), ("fork", "cal"), ("fork", "mail"), ("cal", "send"), ("mail", "send"), ("send", "end")])


def test_parallel_with_join_all_is_correct_in_every_interleaving():
    g = grade(parallel("all"), key(order=[["calendar_list", "gmail_send"], ["gmail_search", "gmail_send"]],
                                   every_run=["calendar_list", "gmail_search", "gmail_send"]), CATALOG)
    assert g.correct is True


def test_parallel_into_join_any_can_send_early_and_twice():
    g = grade(parallel("any"), key(order=[["calendar_list", "gmail_send"]]), CATALOG)
    assert g.correct is False
    assert "gmail_send can run before calendar_list" in g.reasons


def test_choice_into_join_all_gets_stuck():
    stuck = draft(
        [node("pick", "router"), tool("a", "gmail_search"), tool("b", "web_search"), node("both", "llm", join="all")],
        [("start", "pick"), ("pick", "a", "x"), ("pick", "b", "y"), ("a", "both"), ("b", "both"), ("both", "end")])
    g = grade(stuck, key(), CATALOG)
    assert g.correct is False and g.reasons[0].startswith("a run gets stuck")


# ---------- loop ----------

def test_review_loop():
    loop = draft(
        [tool("read", "gmail_read"), node("write", "llm", join="any"), node("review", "human"),
         tool("send", "gmail_send")],
        [("start", "read"), ("read", "write"), ("write", "review"), ("review", "write", "changes"),
         ("review", "send", "approve"), ("send", "end")])
    k = key(every_run=["gmail_read", "human", "gmail_send"], order=[["human", "gmail_send"]],
            needs=["human", "loop", "choice"])
    g = grade(loop, k, CATALOG)
    assert g.correct is True and g.runs_finished >= 1


def test_answer_key_rejects_unknown_fields():
    with pytest.raises(ValueError):
        AnswerKey.from_dict({"must_use": [], "expected_data": {}})
    with pytest.raises(ValueError):
        AnswerKey.from_dict({"needs": ["parallel"]})
