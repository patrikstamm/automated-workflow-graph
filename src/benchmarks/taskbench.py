# TaskBench adapter (Shen et al., "TaskBench: Benchmarking LLMs for Task Automation", 2023).
# Data: https://github.com/microsoft/JARVIS/tree/main/taskbench, one folder per domain.
# We use data_dailylifeapis: its links mean "A runs before B" (temporal), like our edges.
#
#   tool_desc.json  {"nodes": [{"id", "desc", "parameters": [{"name", "type", "desc"}]}]}
#   data.json       one JSON object per line: id, type (single/chain/dag), n_tools, instruction,
#                   tool_nodes [{"task", "arguments": [{"name", "value"}]}], tool_links [{"source", "target"}]
#                   (the list fields are JSON stored inside strings)
#
# This module (1) turns TaskBench tools into our catalog and prompt lines, (2) turns our draft into a
# TaskBench prediction, and (3) scores predictions the way TaskBench's evaluate.py does in temporal mode.
# We score ourselves because evaluate.py reads task_nodes/task_links while the released data.json
# uses tool_nodes/tool_links.
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from src.humanprompt import UserRequest
from src.schema import ToolSpec, WorkflowDraft

# TaskBench parameter types -> JSON types our format check knows. "date" values are plain strings.
TYPE_MAP = {"string": "string", "date": "string", "number": "number", "integer": "integer",
            "boolean": "boolean", "array": "array", "list": "array", "object": "object"}


# ---------- download ----------

DATA_FILES = ("tool_desc.json", "data.json")
RAW_URL = "https://raw.githubusercontent.com/microsoft/JARVIS/main/taskbench/{domain}/{name}"


def ensure_data(data_dir: str | Path, log=print) -> list[str]:
    """Download tool_desc.json and data.json (about 9 MB) from TaskBench's GitHub repo if they are missing.
    The domain is the folder name, e.g. data_dailylifeapis. Returns the names of the files downloaded.
    Each file is written to a .part file first, so a broken download never leaves a half file behind."""
    from urllib.request import urlopen

    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    fetched = []
    for name in DATA_FILES:
        target = data_dir / name
        if target.exists():
            continue
        url = RAW_URL.format(domain=data_dir.name, name=name)
        log(f"Downloading {url}")
        part = target.with_name(name + ".part")
        with urlopen(url, timeout=60) as response, open(part, "wb") as f:
            while chunk := response.read(1 << 16):
                f.write(chunk)
        part.replace(target)
        fetched.append(name)
    return fetched


# ---------- tools ----------

@dataclass(frozen=True)
class TBParam:
    name: str
    type: str
    desc: str = ""


@dataclass(frozen=True)
class TBTool:
    id: str
    desc: str
    params: tuple[TBParam, ...]


def load_tools(path: str | Path) -> list[TBTool]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    nodes = data["nodes"] if isinstance(data, dict) else data
    return [
        TBTool(t["id"], t.get("desc", ""),
               tuple(TBParam(p["name"], p.get("type", "string"), p.get("desc", "")) for p in t.get("parameters", [])))
        for t in nodes
    ]


def catalog_from_tools(tools: list[TBTool]) -> dict[str, ToolSpec]:
    """Our format check's view of the tools. Unknown types accept any value."""
    return {t.id: ToolSpec(t.id, {p.name: TYPE_MAP.get(p.type.lower()) for p in t.params}) for t in tools}


def tool_docs(tools: list[TBTool]) -> dict[str, str]:
    """One prompt line per tool, e.g. 'get_weather(city: string - the city, ...): Get the weather ...'."""
    docs = {}
    for t in tools:
        params = ", ".join(f"{p.name}: {p.type}" + (f" - {p.desc}" if p.desc else "") for p in t.params)
        docs[t.id] = f"{t.id}({params}): {t.desc}"
    return docs


def make_request(instruction: str, tools: list[TBTool]) -> UserRequest:
    """A UserRequest that offers every TaskBench tool (as TaskBench does)."""
    return UserRequest(text=" ".join(instruction.split()), tools=[t.id for t in tools], tool_docs=tool_docs(tools))


# ---------- examples ----------

@dataclass(frozen=True)
class TBExample:
    id: str
    type: str                  # "single", "chain" or "dag"
    instruction: str
    nodes: list[dict]          # [{"task": tool id, "arguments": [{"name", "value"}]}]
    links: list[dict]          # [{"source": tool id, "target": tool id}]


def _field(record: dict, *keys: str, default=None):
    """First present key; list fields may be JSON stored in a string."""
    for k in keys:
        if k in record:
            value = record[k]
            if isinstance(value, str) and value[:1] in "[{":
                return json.loads(value)
            return value
    return default


def parse_example(record: dict) -> TBExample:
    return TBExample(
        id=str(record["id"]),
        type=record.get("type", "unknown"),
        instruction=_field(record, "instruction", "user_request", default=""),
        nodes=_field(record, "tool_nodes", "task_nodes", default=[]),
        links=_field(record, "tool_links", "task_links", default=[]),
    )


def load_examples(path: str | Path, limit: int | None = None,
                  types: set[str] | None = None) -> list[TBExample]:
    """Read data.json line by line (it is large) and keep the first `limit` matching examples."""
    out: list[TBExample] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            ex = parse_example(json.loads(line))
            if types and ex.type not in types:
                continue
            out.append(ex)
            if limit and len(out) >= limit:
                break
    return out


def invalid_reason(ex: TBExample, catalog: dict[str, ToolSpec]) -> str:
    """Why an example cannot be solved or scored fairly, or "" when it is fine. In the released
    dailylifeapis data about 6% of answers use a tool missing from tool_desc.json, and a few have
    arguments without a name or links without a source/target."""
    if not ex.nodes:
        return "no tools in answer"
    for n in ex.nodes:
        if not isinstance(n, dict) or n.get("task") not in catalog:
            return f"unknown tool {n.get('task') if isinstance(n, dict) else n}"
        if any(not (isinstance(a, dict) and "name" in a and "value" in a) for a in n.get("arguments", [])):
            return f"malformed argument in {n['task']}"
    if any(not (isinstance(l, dict) and "source" in l and "target" in l) for l in ex.links):
        return "malformed link"
    return ""


# ---------- "ours" mode: TaskBench requests, our own tools (src/catalog.py) ----------
# Only TaskBench tools with a clear counterpart are mapped; an example is used only when every tool in
# its answer is mapped. TaskBench parameter -> our parameter; unmapped parameters (e.g. "engine") are dropped.
OUR_TOOLS: dict[str, tuple[str, dict[str, str]]] = {
    "send_email":              ("gmail_send",      {"email_address": "to", "content": "body"}),
    "search_by_engine":        ("web_search",      {"query": "query"}),
    "get_news_for_topic":      ("web_search",      {"topic": "query"}),
    "organize_meeting_online": ("calendar_create", {"topic": "title"}),
}
# Our parameters that a translated answer can contain; others (e.g. gmail_send "subject") are not scored.
OUR_SCORED_ARGS: dict[str, set[str]] = defaultdict(set)
for _ours, _params in OUR_TOOLS.values():
    OUR_SCORED_ARGS[_ours] |= set(_params.values())


def to_our_tools(ex: TBExample) -> TBExample | None:
    """The example with its answer rewritten in our tool names, or None if a tool has no counterpart."""
    if any(n.get("task") not in OUR_TOOLS for n in ex.nodes):
        return None
    nodes = []
    for n in ex.nodes:
        ours, params = OUR_TOOLS[n["task"]]
        args = [{"name": params[a["name"]], "value": a["value"]}
                for a in n.get("arguments", []) if isinstance(a, dict) and a.get("name") in params]
        nodes.append({"task": ours, "arguments": args})
    links = [{"source": OUR_TOOLS[l["source"]][0], "target": OUR_TOOLS[l["target"]][0]}
             for l in ex.links if l.get("source") in OUR_TOOLS and l.get("target") in OUR_TOOLS]
    return TBExample(ex.id, ex.type, ex.instruction, nodes, links)


def keep_scored_args(pred: dict) -> dict:
    """Drop arguments of ours that TaskBench answers cannot contain, so they do not count as wrong."""
    nodes = [{**n, "arguments": [a for a in n["arguments"] if a["name"] in OUR_SCORED_ARGS.get(n["task"], ())]}
             for n in pred["task_nodes"]]
    return {**pred, "task_nodes": nodes}


# ---------- offline check: the correct answer written as our draft ----------

PLACEHOLDER = {"array": "[]", "object": "{}", "integer": "0", "number": "0", "boolean": "false"}


def answer_to_draft(ex: TBExample, catalog: dict[str, ToolSpec]) -> dict:
    """The example's correct answer as a draft in our format (what a perfect LLM would write).
    Used by `run_taskbench.py --provider fake` to test the whole pipeline without an API.
    Every catalog parameter is filled: from the answer when it has it, otherwise a placeholder
    ("TBD", "[]", ...), because our format check requires all parameters."""
    nodes, id_of = [{"id": "start", "kind": "start"}], {}
    for i, n in enumerate(ex.nodes, 1):
        node_id = f"step_{i}"
        id_of.setdefault(n["task"], node_id)            # links name tools; first use wins
        given = {a["name"]: str(a["value"]) for a in n.get("arguments", []) if isinstance(a, dict) and "name" in a}
        spec = catalog.get(n["task"])
        params = spec.params if spec else {}
        args = [{"name": p, "value": given.get(p, PLACEHOLDER.get(t, "TBD"))} for p, t in params.items()]
        nodes.append({"id": node_id, "kind": "tool", "tool": n["task"], "args": args})
    nodes.append({"id": "end", "kind": "end"})

    edges = []
    for l in ex.links:
        s, t = id_of.get(l.get("source")), id_of.get(l.get("target"))
        if s and t and s != t and {"source": s, "target": t} not in edges:
            edges.append({"source": s, "target": t})
    tool_ids = [n["id"] for n in nodes[1:-1]]
    has_in = {e["target"] for e in edges}
    has_out = {e["source"] for e in edges}
    edges = ([{"source": "start", "target": i} for i in tool_ids if i not in has_in] + edges
             + [{"source": i, "target": "end"} for i in tool_ids if i not in has_out])

    incoming = defaultdict(int)
    for e in edges:
        incoming[e["target"]] += 1
    for n in nodes:
        if incoming[n["id"]] > 1:
            n["join"] = "all"
    return {"name": f"taskbench_{ex.id}", "nodes": nodes, "edges": edges}


# ---------- our draft -> TaskBench prediction ----------

def draft_to_prediction(draft: WorkflowDraft | None) -> dict:
    """Keep only tool nodes. A link A->B is added when B is the next tool after A on some path,
    passing only through non-tool nodes (llm, human, router, gateways). Router branches are all kept,
    because TaskBench has no conditions. "$name" argument values are kept as written."""
    if draft is None:
        return {"task_steps": [], "task_nodes": [], "task_links": []}

    by_id = {n.id: n for n in draft.nodes}
    succ: dict[str, list[str]] = defaultdict(list)
    for e in draft.edges:
        if e.source in by_id and e.target in by_id:
            succ[e.source].append(e.target)

    order = _topological_order(draft)
    tools = [by_id[i] for i in order if by_id[i].kind == "tool" and by_id[i].tool]

    links: list[tuple[str, str]] = []
    for t in tools:
        seen, stack = set(), list(succ[t.id])
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            node = by_id[cur]
            if node.kind == "tool" and node.tool:
                pair = (t.tool, node.tool)
                if pair not in links:
                    links.append(pair)
                continue                      # stop at the next tool
            stack.extend(succ[cur])

    return {
        "task_steps": [f"Step {i}: call {t.tool}" for i, t in enumerate(tools, 1)],
        "task_nodes": [{"task": t.tool, "arguments": [{"name": a.name, "value": a.value} for a in t.args]}
                       for t in tools],
        "task_links": [{"source": s, "target": d} for s, d in links],
    }


def _topological_order(draft: WorkflowDraft) -> list[str]:
    """Kahn's algorithm in node-list order; nodes left in a cycle are appended in list order."""
    ids = [n.id for n in draft.nodes]
    indeg = {i: 0 for i in ids}
    succ: dict[str, list[str]] = defaultdict(list)
    for e in draft.edges:
        if e.source in indeg and e.target in indeg:
            succ[e.source].append(e.target)
            indeg[e.target] += 1
    ready = [i for i in ids if indeg[i] == 0]
    order: list[str] = []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for nxt in succ[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
    return order + [i for i in ids if i not in order]


# ---------- scoring (TaskBench evaluate.py, temporal mode) ----------

def _sets(nodes: list[dict], links: list[dict]) -> dict[str, set]:
    """Malformed entries (no task, argument without a name, link without both ends) are skipped."""
    nodes = [n for n in nodes if isinstance(n, dict) and "task" in n]
    args = [(n["task"], a) for n in nodes for a in n.get("arguments", []) if isinstance(a, dict) and "name" in a]
    return {
        "node": {n["task"] for n in nodes},
        "link": {(l["source"], l["target"]) for l in links
                 if isinstance(l, dict) and "source" in l and "target" in l},
        "arg_name": {(t, a["name"]) for t, a in args},
        "arg_value": {(t, a["name"], str(a.get("value", ""))) for t, a in args},
    }


def _f1(tp: int, fp: int, fn: int) -> dict:
    """None when there is nothing to score (no items in answers or predictions, e.g. links of single-tool tasks)."""
    if tp + fp + fn == 0:
        return {"precision": None, "recall": None, "f1": None}
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4),
            "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def score(examples: list[TBExample], predictions: dict[str, dict]) -> dict:
    """Micro F1 over all examples for tools (node), links (edge), argument names and argument
    name+value, overall and per type. Matching is exact, as in evaluate.py. An example without a
    prediction counts as an empty prediction (evaluate.py would skip it instead)."""
    groups: dict[str, list[TBExample]] = defaultdict(list)
    for ex in examples:
        groups["overall"].append(ex)
        groups[ex.type].append(ex)

    result = {}
    for group, exs in groups.items():
        counts = {k: [0, 0, 0] for k in ("node", "link", "arg_name", "arg_value")}
        for ex in exs:
            pred = predictions.get(ex.id) or {}
            gold = _sets(ex.nodes, ex.links)
            got = _sets(pred.get("task_nodes", []), pred.get("task_links", []))
            for k, c in counts.items():
                c[0] += len(gold[k] & got[k])
                c[1] += len(got[k] - gold[k])
                c[2] += len(gold[k] - got[k])
        result[group] = {"examples": len(exs), **{k: _f1(*c) for k, c in counts.items()}}
    return result
