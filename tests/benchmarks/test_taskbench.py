# TaskBench adapter: loading, draft -> prediction conversion, scoring, and the runner (fake LLM, no API key).
import json

import pytest

import src.generation.generate as gen_module
from src.benchmarks.taskbench import (
    catalog_from_tools, draft_to_prediction, invalid_reason, keep_scored_args, load_examples, load_tools,
    make_request, parse_example, score, to_our_tools,
)
from src.llm import LLMResult
from src.prompt import build_system_prompt
from src.schema import WorkflowDraft

TOOL_DESC = {"nodes": [
    {"id": "get_weather", "desc": "Get the weather for a city on a day",
     "parameters": [{"name": "city", "type": "string", "desc": "The city"},
                    {"name": "date", "type": "date", "desc": "The day"}]},
    {"id": "send_email", "desc": "Send an email",
     "parameters": [{"name": "to", "type": "string", "desc": "Recipient"},
                    {"name": "content", "type": "string", "desc": "Body"}]},
    {"id": "set_alarm", "desc": "Set an alarm",
     "parameters": [{"name": "time", "type": "string", "desc": "When"}]},
]}

# As in the released data.json: the list fields are JSON stored in strings.
CHAIN = {
    "id": "00000001", "seed": 1, "n_tools": 2, "type": "chain",
    "instruction": "Check the weather in Paris on Friday and email it to bob@example.com.",
    "tool_steps": json.dumps(["Step 1: get weather", "Step 2: send email"]),
    "tool_nodes": json.dumps([
        {"task": "get_weather", "arguments": [{"name": "city", "value": "Paris"}, {"name": "date", "value": "Friday"}]},
        {"task": "send_email", "arguments": [{"name": "to", "value": "bob@example.com"},
                                             {"name": "content", "value": "<weather>"}]},
    ]),
    "tool_links": json.dumps([{"source": "get_weather", "target": "send_email"}]),
}
SINGLE = {
    "id": "00000002", "seed": 2, "n_tools": 1, "type": "single",
    "instruction": "Set an alarm for 7am.",
    "tool_nodes": json.dumps([{"task": "set_alarm", "arguments": [{"name": "time", "value": "7am"}]}]),
    "tool_links": "[]",
}

# What a good answer for CHAIN looks like in our draft format: weather -> llm -> human approval -> email.
CHAIN_DRAFT = {
    "name": "weather_mail",
    "nodes": [
        {"id": "start", "kind": "start"},
        {"id": "weather", "kind": "tool", "tool": "get_weather",
         "args": [{"name": "city", "value": "Paris"}, {"name": "date", "value": "Friday"}], "writes": ["forecast"]},
        {"id": "write", "kind": "llm", "task": "Write the email", "reads": ["forecast"], "writes": ["body"]},
        {"id": "approve", "kind": "human", "task": "Approve the email", "reads": ["body"]},
        {"id": "mail", "kind": "tool", "tool": "send_email",
         "args": [{"name": "to", "value": "bob@example.com"}, {"name": "content", "value": "$body"}],
         "reads": ["body"]},
        {"id": "end", "kind": "end"},
    ],
    "edges": [
        {"source": "start", "target": "weather"}, {"source": "weather", "target": "write"},
        {"source": "write", "target": "approve"}, {"source": "approve", "target": "mail"},
        {"source": "mail", "target": "end"},
    ],
}
SINGLE_DRAFT = {
    "name": "alarm",
    "nodes": [
        {"id": "start", "kind": "start"},
        {"id": "alarm", "kind": "tool", "tool": "set_alarm", "args": [{"name": "time", "value": "7am"}]},
        {"id": "end", "kind": "end"},
    ],
    "edges": [{"source": "start", "target": "alarm"}, {"source": "alarm", "target": "end"}],
}


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data_dailylifeapis"
    d.mkdir()
    (d / "tool_desc.json").write_text(json.dumps(TOOL_DESC))
    (d / "data.json").write_text(json.dumps(CHAIN) + "\n" + json.dumps(SINGLE) + "\n")
    return d


def draft(d: dict) -> WorkflowDraft:
    return WorkflowDraft.model_validate(d)


# ---------- loading ----------

def test_tools_become_catalog_and_prompt_lines(data_dir):
    tools = load_tools(data_dir / "tool_desc.json")
    catalog = catalog_from_tools(tools)
    assert catalog["get_weather"].params == {"city": "string", "date": "string"}   # date -> string

    request = make_request("  Check   the weather. ", tools)
    assert request.text == "Check the weather."
    assert request.tools == ["get_weather", "send_email", "set_alarm"]
    prompt = build_system_prompt(request)
    assert "- get_weather(city: string - The city, date: date - The day): Get the weather" in prompt
    assert "gmail_send" not in prompt          # only TaskBench tools are offered


def test_parse_example_decodes_string_fields():
    ex = parse_example(CHAIN)
    assert (ex.id, ex.type) == ("00000001", "chain")
    assert [n["task"] for n in ex.nodes] == ["get_weather", "send_email"]
    assert ex.links == [{"source": "get_weather", "target": "send_email"}]


def test_load_examples_limit_and_types(data_dir):
    assert [e.id for e in load_examples(data_dir / "data.json")] == ["00000001", "00000002"]
    assert [e.id for e in load_examples(data_dir / "data.json", limit=1)] == ["00000001"]
    assert [e.id for e in load_examples(data_dir / "data.json", types={"single"})] == ["00000002"]


# ---------- draft -> prediction ----------

def test_links_skip_llm_and_human_steps():
    pred = draft_to_prediction(draft(CHAIN_DRAFT))
    assert [n["task"] for n in pred["task_nodes"]] == ["get_weather", "send_email"]
    assert pred["task_links"] == [{"source": "get_weather", "target": "send_email"}]
    assert pred["task_nodes"][1]["arguments"][1] == {"name": "content", "value": "$body"}


def test_router_branches_are_all_kept():
    d = {
        "name": "branchy",
        "nodes": [
            {"id": "start", "kind": "start"},
            {"id": "weather", "kind": "tool", "tool": "get_weather",
             "args": [{"name": "city", "value": "Oslo"}, {"name": "date", "value": "today"}], "writes": ["w"]},
            {"id": "pick", "kind": "router", "reads": ["w"]},
            {"id": "mail", "kind": "tool", "tool": "send_email",
             "args": [{"name": "to", "value": "a@b.c"}, {"name": "content", "value": "rain"}]},
            {"id": "alarm", "kind": "tool", "tool": "set_alarm", "args": [{"name": "time", "value": "6am"}]},
            {"id": "end", "kind": "end", "join": "any"},
        ],
        "edges": [
            {"source": "start", "target": "weather"}, {"source": "weather", "target": "pick"},
            {"source": "pick", "target": "mail", "condition": "rain"},
            {"source": "pick", "target": "alarm", "condition": "sun"},
            {"source": "mail", "target": "end"}, {"source": "alarm", "target": "end"},
        ],
    }
    links = {(l["source"], l["target"]) for l in draft_to_prediction(draft(d))["task_links"]}
    assert links == {("get_weather", "send_email"), ("get_weather", "set_alarm")}


def test_no_draft_gives_empty_prediction():
    assert draft_to_prediction(None) == {"task_steps": [], "task_nodes": [], "task_links": []}


# ---------- scoring ----------

def test_perfect_prediction_scores_one():
    examples = [parse_example(CHAIN), parse_example(SINGLE)]
    preds = {"00000001": {"task_nodes": parse_example(CHAIN).nodes, "task_links": parse_example(CHAIN).links},
             "00000002": {"task_nodes": parse_example(SINGLE).nodes, "task_links": []}}
    s = score(examples, preds)
    for k in ("node", "link", "arg_name", "arg_value"):
        assert s["overall"][k]["f1"] == 1.0
    assert (s["overall"]["examples"], s["chain"]["examples"], s["single"]["examples"]) == (2, 1, 1)


def test_partial_prediction():
    examples = [parse_example(CHAIN)]
    pred = draft_to_prediction(draft(CHAIN_DRAFT))   # content is "$body", gold is "<weather>"
    s = score(examples, {"00000001": pred})["overall"]
    assert s["node"]["f1"] == 1.0 and s["link"]["f1"] == 1.0 and s["arg_name"]["f1"] == 1.0
    assert s["arg_value"] == {"precision": 0.75, "recall": 0.75, "f1": 0.75}   # 3 of 4 values match


def test_invalid_examples_are_detected_and_malformed_entries_skipped(data_dir):
    catalog = catalog_from_tools(load_tools(data_dir / "tool_desc.json"))
    assert invalid_reason(parse_example(CHAIN), catalog) == ""
    unknown = parse_example({**SINGLE, "tool_nodes": json.dumps([{"task": "pay_bill", "arguments": []}])})
    assert invalid_reason(unknown, catalog) == "unknown tool pay_bill"
    odd_nodes = [{"task": "set_alarm", "arguments": [{"name": "time", "value": "7am"}, {"operation": "buy"}]}]
    odd = parse_example({**SINGLE, "tool_nodes": json.dumps(odd_nodes), "tool_links": json.dumps([{"source": "x"}])})
    assert invalid_reason(odd, catalog) == "malformed argument in set_alarm"
    s = score([odd], {odd.id: {"task_nodes": odd_nodes[:1], "task_links": []}})["overall"]
    assert s["arg_value"]["f1"] == 1.0 and s["link"]["f1"] is None  # broken entries ignored, no crash


def test_missing_prediction_counts_as_empty():
    s = score([parse_example(SINGLE)], {})["overall"]
    assert s["node"] == {"precision": 0.0, "recall": 0.0, "f1": 0.0}


# ---------- runner, with a fake LLM ----------

class FakeLLM:
    """Answers by matching a word of the instruction, so A and B can run in any order."""

    def __init__(self):
        self.calls = 0

    def __call__(self, provider, system, messages, schema=None):
        self.calls += 1
        text = SINGLE_DRAFT if "alarm" in messages[0]["content"] else CHAIN_DRAFT
        return LLMResult(text=json.dumps(text), input_tokens=100, output_tokens=20, thinking_tokens=0,
                         seconds=0.1, stop_reason="STOP", provider=provider, model="fake-model")


def test_runner_writes_predictions_and_metrics_and_resumes(data_dir, tmp_path, monkeypatch):
    import scripts.run_taskbench as runner

    fake = FakeLLM()
    monkeypatch.setattr(gen_module, "call", fake)
    out = tmp_path / "out"
    argv = ["--data-dir", str(data_dir), "--out", str(out), "--limit", "0"]
    runner.main(argv)

    assert fake.calls == 4                                  # 2 examples x 2 conditions, all pass first time
    preds = [json.loads(l) for l in (out / "predictions_B.jsonl").read_text().splitlines()]
    assert [p["id"] for p in preds] == ["00000001", "00000002"]
    runs = [json.loads(l) for l in (out / "runs_A.jsonl").read_text().splitlines()]
    assert {r["status"] for r in runs} == {"PASS"}
    metrics = json.loads((out / "metrics.json").read_text())
    assert metrics["A"]["scores"]["overall"]["node"]["f1"] == 1.0
    assert metrics["B"]["status"] == {"PASS": 2}

    runner.main(argv)                                       # second run: nothing left to do
    assert fake.calls == 4
    assert len((out / "predictions_A.jsonl").read_text().splitlines()) == 2


def test_runner_retries_examples_that_errored(data_dir, tmp_path, monkeypatch):
    import scripts.run_taskbench as runner

    good = FakeLLM()
    def flaky(provider, system, messages, schema=None):
        if "alarm" in messages[0]["content"]:
            raise RuntimeError("503 UNAVAILABLE")      # e.g. provider overloaded
        return good(provider, system, messages, schema)

    monkeypatch.setattr(gen_module, "call", flaky)
    out = tmp_path / "out"
    argv = ["--data-dir", str(data_dir), "--out", str(out), "--limit", "0", "--conditions", "A"]
    runner.main(argv)
    metrics = json.loads((out / "metrics.json").read_text())["A"]
    assert metrics["status"] == {"PASS": 1, "ERROR": 1}
    assert metrics["scores"]["overall"]["examples"] == 1          # the error is not scored as an empty answer

    monkeypatch.setattr(gen_module, "call", good)                 # provider is back
    runner.main(argv)
    metrics = json.loads((out / "metrics.json").read_text())["A"]
    assert metrics["status"] == {"PASS": 2}
    assert metrics["scores"]["single"]["link"]["f1"] is None      # single-tool tasks have no links to score


# ---------- "ours" mode: TaskBench requests with our catalog tools ----------

EMAIL = {
    "id": "00000003", "type": "single", "instruction": "Email bob@example.com that the report is ready.",
    "tool_nodes": json.dumps([{"task": "send_email", "arguments": [
        {"name": "email_address", "value": "bob@example.com"}, {"name": "content", "value": "The report is ready."}]}]),
    "tool_links": "[]",
}
OUR_EMAIL_DRAFT = {
    "name": "mail_bob",
    "nodes": [
        {"id": "start", "kind": "start"},
        {"id": "mail", "kind": "tool", "tool": "gmail_send",
         "args": [{"name": "to", "value": "bob@example.com"}, {"name": "subject", "value": "Report"},
                  {"name": "body", "value": "The report is ready."}]},
        {"id": "end", "kind": "end"},
    ],
    "edges": [{"source": "start", "target": "mail"}, {"source": "mail", "target": "end"}],
}


def test_answers_are_translated_to_our_tools():
    ours = to_our_tools(parse_example(EMAIL))
    assert ours.nodes == [{"task": "gmail_send", "arguments": [
        {"name": "to", "value": "bob@example.com"}, {"name": "body", "value": "The report is ready."}]}]
    assert to_our_tools(parse_example(CHAIN)) is None          # get_weather has no counterpart


def test_our_extra_arguments_are_not_scored():
    pred = keep_scored_args(draft_to_prediction(draft(OUR_EMAIL_DRAFT)))
    assert [a["name"] for a in pred["task_nodes"][0]["arguments"]] == ["to", "body"]   # "subject" dropped
    s = score([to_our_tools(parse_example(EMAIL))], {"00000003": pred})["overall"]
    assert s["node"]["f1"] == s["arg_value"]["f1"] == 1.0


def test_runner_with_our_tools(tmp_path, monkeypatch):
    import scripts.run_taskbench as runner

    d = tmp_path / "data"
    d.mkdir()
    real_send_email = {"id": "send_email", "desc": "Send an email", "parameters": [
        {"name": "email_address", "type": "string"}, {"name": "content", "type": "string"}]}
    tools = [t for t in TOOL_DESC["nodes"] if t["id"] != "send_email"] + [real_send_email]
    (d / "tool_desc.json").write_text(json.dumps({"nodes": tools}))
    (d / "data.json").write_text("\n".join(json.dumps(x) for x in (CHAIN, SINGLE, EMAIL)) + "\n")

    seen = []
    def fake(provider, system, messages, schema=None):
        seen.append(system)
        return LLMResult(text=json.dumps(OUR_EMAIL_DRAFT), input_tokens=1, output_tokens=1, thinking_tokens=0,
                         seconds=0.1, stop_reason="STOP", provider=provider, model="fake-model")
    monkeypatch.setattr(gen_module, "call", fake)

    out = tmp_path / "out"
    runner.main(["--data-dir", str(d), "--out", str(out), "--tools", "ours", "--conditions", "A"])
    assert len(seen) == 1                                        # only the email example has our tools
    assert "gmail_send(" in seen[0] and "get_weather" not in seen[0]
    metrics = json.loads((out / "metrics.json").read_text())["A"]
    assert metrics["scores"]["overall"]["examples"] == 1
    assert metrics["scores"]["overall"]["node"]["f1"] == 1.0


def test_fake_provider_runs_the_correct_answer_through_the_real_pipeline(data_dir, tmp_path, monkeypatch):
    import scripts.run_taskbench as runner

    def no_api(*a, **k):
        raise AssertionError("fake provider must not call an LLM")
    monkeypatch.setattr(gen_module, "call", no_api)

    out = tmp_path / "out"
    runner.main(["--data-dir", str(data_dir), "--out", str(out), "--limit", "0", "--provider", "fake"])
    metrics = json.loads((out / "metrics.json").read_text())
    for cond in ("A", "B"):
        assert metrics[cond]["status"] == {"PASS": 2}
        s = metrics[cond]["scores"]["overall"]
        assert s["node"]["f1"] == s["link"]["f1"] == s["arg_value"]["f1"] == 1.0
    assert gen_module.call is no_api                                   # restored afterwards


def test_answer_to_draft_fills_missing_parameters():
    from src.benchmarks.taskbench import answer_to_draft
    from src.catalog import TOOLS
    from src.schema import check_format, specs_from_tools

    catalog = specs_from_tools(TOOLS)
    d = answer_to_draft(to_our_tools(parse_example(EMAIL)), catalog)
    mail = d["nodes"][1]
    assert {a["name"]: a["value"] for a in mail["args"]} == {
        "to": "bob@example.com", "subject": "TBD", "body": "The report is ready."}
    assert check_format(draft(d), catalog) == []


def test_runner_stops_without_data(tmp_path):
    import scripts.run_taskbench as runner
    with pytest.raises(SystemExit, match="tool_desc.json"):
        runner.main(["--data-dir", str(tmp_path / "missing"), "--no-download"])


class FakeResponse:
    def __init__(self, body: bytes):
        self.body = body

    def read(self, n=-1):
        chunk, self.body = self.body[:n], self.body[n:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_missing_data_is_downloaded_once(tmp_path, monkeypatch):
    import urllib.request
    from src.benchmarks.taskbench import ensure_data

    files = {"tool_desc.json": json.dumps(TOOL_DESC).encode(), "data.json": (json.dumps(SINGLE) + "\n").encode()}
    urls = []
    def fake_urlopen(url, timeout=None):
        urls.append(url)
        return FakeResponse(files[url.rsplit("/", 1)[1]])
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    d = tmp_path / "data_dailylifeapis"
    assert ensure_data(d, log=lambda *_: None) == ["tool_desc.json", "data.json"]
    assert urls[0] == ("https://raw.githubusercontent.com/microsoft/JARVIS/main/taskbench/"
                       "data_dailylifeapis/tool_desc.json")
    assert [e.id for e in load_examples(d / "data.json")] == ["00000002"]
    assert not list(d.glob("*.part"))
    assert ensure_data(d, log=lambda *_: None) == []                 # already there: nothing downloaded
    assert len(urls) == 2


def test_failed_download_leaves_no_file(tmp_path, monkeypatch):
    import urllib.request
    from src.benchmarks.taskbench import ensure_data

    def offline(url, timeout=None):
        raise OSError("no internet")
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    with pytest.raises(OSError):
        ensure_data(tmp_path / "data_dailylifeapis", log=lambda *_: None)
    assert not (tmp_path / "data_dailylifeapis" / "tool_desc.json").exists()
