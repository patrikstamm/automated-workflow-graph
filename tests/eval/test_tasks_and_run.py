# Benchmark task files and the runner (DECISIONS.md section 8). The runner is tested with a fake LLM.
import json

import pytest

import src.generation.generate as gen_module
from eval import run as runner
from eval.tasks import CATEGORIES, TASK_DIR, load_task, load_tasks
from src.llm import LLMResult


def test_pilot_tasks_load_two_per_category():
    tasks = load_tasks()
    assert len(tasks) == 12
    assert sorted(t.category for t in tasks) == sorted(c for c in CATEGORIES for _ in range(2))


def test_verify_part_only_holds_what_the_prompt_states():
    tasks = {t.id: t for t in load_tasks()}
    assert tasks["human_02"].verify_config().require_human is True
    assert tasks["human_02"].verify_config().sensitive_tools == {"gmail_send"}
    assert tasks["linear_01"].verify_config().order_rules == ()       # the answer key's order stays hidden


def test_bad_task_files_are_rejected(tmp_path):
    good = json.loads((TASK_DIR / "trap_01.json").read_text())
    cases = {
        "id": {**good, "id": "other"},
        "tool": {**good, "tools": ["fax_send"]},
        "key": {**good, "answer_key": {"must_use": ["calendar_create"]}},   # not offered by the task
    }
    for name, data in cases.items():
        path = tmp_path / "trap_01.json"
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            load_task(path)


SUMMARY = {
    "name": "summarise",
    "nodes": [
        {"id": "start", "kind": "start"},
        {"id": "find", "kind": "tool", "tool": "gmail_search", "args": [{"name": "query", "value": "newest 5"}]},
        {"id": "sum", "kind": "llm", "task": "Summarise the emails"},
        {"id": "end", "kind": "end"},
    ],
    "edges": [{"source": "start", "target": "find"}, {"source": "find", "target": "sum"},
              {"source": "sum", "target": "end"}],
}
SENDS_TOO = {**SUMMARY, "nodes": SUMMARY["nodes"][:3] + [
    {"id": "mail", "kind": "tool", "tool": "gmail_send",
     "args": [{"name": "to", "value": "me"}, {"name": "subject", "value": "s"}, {"name": "body", "value": "b"}]},
    SUMMARY["nodes"][3]],
    "edges": SUMMARY["edges"][:2] + [{"source": "sum", "target": "mail"}, {"source": "mail", "target": "end"}]}


@pytest.fixture
def fake_llm(monkeypatch):
    answers = []

    def call(provider, system, messages, schema=None):
        return LLMResult(text=json.dumps(answers.pop(0)), input_tokens=10, output_tokens=5, seconds=0.1,
                         stop_reason="STOP", provider=provider, model="fake-model")
    monkeypatch.setattr(gen_module, "call", call)
    return answers


def test_runner_grades_and_skips_done_runs(tmp_path, fake_llm):
    out = tmp_path / "runs.jsonl"
    fake_llm += [SUMMARY, SENDS_TOO]
    runner.main(["--tasks", "trap_01", "--conditions", "A", "--repeats", "2", "--out", str(out)])
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [(r["repeat"], r["correct"]) for r in rows] == [(1, True), (2, False)]
    assert rows[1]["grade_reasons"] == ["uses gmail_send, which the task does not ask for"]
    assert rows[0]["status"] == "PASS" and rows[0]["model"] == "fake-model"

    runner.main(["--tasks", "trap_01", "--conditions", "A", "--repeats", "2", "--out", str(out)])
    assert len(out.read_text().splitlines()) == 2            # nothing new: both runs already done


def test_runner_counts_a_format_error_as_wrong(tmp_path, fake_llm):
    out = tmp_path / "runs.jsonl"
    fake_llm.append({"name": "x", "nodes": [], "edges": []})
    runner.main(["--tasks", "trap_01", "--conditions", "A", "--out", str(out)])
    row = json.loads(out.read_text())
    assert row["correct"] is False and row["grade_reasons"][0].startswith("not a valid workflow")
