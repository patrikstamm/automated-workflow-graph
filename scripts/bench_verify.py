# Scalability benchmark for verification (DECISIONS.md section 5.3, suggestion 2).
# Generates graphs of growing size in four families and times every check, AgentProof's and ours.
# No LLM and no API key needed.
#   docker compose run --rm langgraph-app python scripts/bench_verify.py
#   docker compose run --rm langgraph-app python scripts/bench_verify.py --sizes 10 50 --repeats 3
# Writes results/bench_verify.csv and results/bench_verify.meta.json (CPU, Python, bounds).
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import statistics
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.catalog import TOOLS                                            # noqa: E402
from src.schema import WorkflowDraft, check_format, normalize, specs_from_tools  # noqa: E402
from src.verify import OrderRule, VerifyConfig, verify_graph             # noqa: E402

FAMILIES = ("sequence", "nested", "wide_parallel", "rigid_ladder")
SIZES = (10, 20, 50, 100, 200, 500)
# Holds on every family, so the exact order-rule check has to explore every reachable state.
RULE = OrderRule("never_send", "G !tool:gmail_send")
COLUMNS = ("family", "size", "nodes", "edges", "gateways", "origin", "check_id",
           "median_ms", "status", "states", "patterns", "searched", "limit")


# ---------- graph families (size = number of nodes in the draft, start and end included) ----------

class _Builder:
    def __init__(self):
        self.nodes = [{"id": "start", "kind": "start"}]
        self.edges = []

    def llm(self, node_id, join=None):
        node = {"id": node_id, "kind": "llm", "task": f"Do {node_id}"}
        if join:
            node["join"] = join
        self.nodes.append(node)
        return node_id

    def router(self, node_id, join=None):
        node = {"id": node_id, "kind": "router"}
        if join:
            node["join"] = join
        self.nodes.append(node)
        return node_id

    def edge(self, source, target, condition=None):
        self.edges.append({"source": source, "target": target, **({"condition": condition} if condition else {})})

    def draft(self, name, last):
        self.nodes.append({"id": "end", "kind": "end"})
        self.edge(last, "end")
        return {"name": name, "nodes": self.nodes, "edges": self.edges}


def sequence(size):
    # start -> s1 -> ... -> end. Cheap: one sequence fragment.
    b, last = _Builder(), "start"
    for i in range(1, size - 1):
        b.edge(last, b.llm(f"s{i}"))
        last = f"s{i}"
    return b.draft("sequence", last)


def _block_size(depth):
    return 1 if depth == 0 else 2 * _block_size(depth - 1) + 2


def _block(b, depth, prefix):
    # Nested blocks, alternating parallel (join all) and choice (join any). Returns (first, last).
    if depth == 0:
        return b.llm(prefix), prefix
    parallel = depth % 2 == 1
    split = b.llm(f"{prefix}_fork") if parallel else b.router(f"{prefix}_pick")
    join = b.llm(f"{prefix}_join", join="all" if parallel else "any")
    for side in ("l", "r"):
        first, last = _block(b, depth - 1, f"{prefix}{side}")
        b.edge(split, first, None if parallel else side)
        b.edge(last, join)
    return split, join


def nested(size):
    # One deep nested block, padded with a sequence. Deep, but decided by pattern alone.
    depth = 0
    while _block_size(depth + 1) <= size - 2:
        depth += 1
    b = _Builder()
    first, last = _block(b, depth, "n")
    b.edge("start", first)
    for i in range(1, size - 2 - _block_size(depth) + 1):
        b.edge(last, b.llm(f"pad{i}"))
        last = f"pad{i}"
    return b.draft("nested", last)


def wide_parallel(size):
    # start -> fork -> size-4 parallel steps -> join (all) -> end. The interleavings grow as 2^width.
    b = _Builder()
    b.edge("start", b.llm("fork"))
    join = "join"
    for i in range(1, size - 3):
        b.edge("fork", b.llm(f"p{i}"))
        b.edge(f"p{i}", join)
    b.llm(join, join="all")
    return b.draft("wide_parallel", join)


def rigid_ladder(size):
    # Two lanes of routers; at every rung each lane may stay or switch lanes. The crossing edges
    # leave no sequence or bond to reduce, so soundness has to search (like Vanhatalo's G0).
    rungs = (size - 4) // 2
    b = _Builder()
    b.edge("start", b.router("pick"))
    for i in range(1, rungs + 1):
        join = "any" if i > 1 else None
        for lane in ("a", "b"):
            (b.router if i < rungs else b.llm)(f"{lane}{i}", join=join)
    b.edge("pick", "a1", "a")
    b.edge("pick", "b1", "b")
    for i in range(1, rungs):
        for lane, other in (("a", "b"), ("b", "a")):
            b.edge(f"{lane}{i}", f"{lane}{i + 1}", "stay")
            b.edge(f"{lane}{i}", f"{other}{i + 1}", "switch")
    b.edge(f"a{rungs}", b.llm("done", join="any"))
    b.edge(f"b{rungs}", "done")
    for i in range(1, size - 4 - 2 * rungs + 1):   # odd sizes: one padding step
        b.edge("done" if i == 1 else f"pad{i - 1}", b.llm(f"pad{i}"))
    return b.draft("rigid_ladder", "done" if size - 4 - 2 * rungs == 0 else f"pad{size - 4 - 2 * rungs}")


GENERATORS = {"sequence": sequence, "nested": nested, "wide_parallel": wide_parallel, "rigid_ladder": rigid_ladder}


def build(family, size):
    draft = WorkflowDraft.model_validate(GENERATORS[family](size))
    errors = check_format(draft, specs_from_tools(TOOLS))
    if errors:
        raise ValueError(f"{family} at size {size} is not well-formed: {errors[0].message}")
    return normalize(draft)


# ---------- timing ----------

def _limit(raw):
    limit = raw.get("limit")
    return limit.get("bound", "") if isinstance(limit, dict) else (limit or "")


def _patterns(raw):
    p = raw.get("patterns")
    return ";".join(f"{k}={v}" for k, v in p.items()) if p else ""


def bench(family, size, config, repeats):
    graph = build(family, size)
    totals, per_check, report = [], {}, None
    for _ in range(repeats):
        start = time.perf_counter()
        report = verify_graph(graph, config)
        totals.append((time.perf_counter() - start) * 1000)
        for key, ms in report.timings_ms.items():
            per_check.setdefault(key, []).append(ms)

    shape = {"family": family, "size": size, **report.graph_size}
    rows = [{**shape, "origin": "all", "check_id": "verify_graph", "median_ms": round(statistics.median(totals), 3),
             "status": report.verdict, "states": "", "patterns": "", "searched": "", "limit": ""}]
    for check in report.checks:
        times = per_check.get(f"{check.origin}.{check.check_id}")
        raw = check.raw if isinstance(check.raw, dict) else {}
        rows.append({**shape, "origin": check.origin, "check_id": check.check_id,
                     "median_ms": round(statistics.median(times), 3) if times else "",
                     "status": check.status, "states": raw.get("states", ""), "patterns": _patterns(raw),
                     "searched": raw.get("searched", ""), "limit": _limit(raw)})
    # Timings shared by several checks, e.g. AgentProof's structural checks run in one call.
    checked = {f"{c.origin}.{c.check_id}" for c in report.checks}
    for key, times in per_check.items():
        if key not in checked:
            origin, check_id = key.split(".", 1)
            rows.append({**shape, "origin": origin, "check_id": check_id,
                         "median_ms": round(statistics.median(times), 3), "status": "", "states": "",
                         "patterns": "", "searched": "", "limit": ""})
    return rows


def run(families, sizes, config, repeats, out):
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for family in families:
            for size in sizes:
                rows = bench(family, size, config, repeats)
                writer.writerows(rows)
                f.flush()
                total = rows[0]
                print(f"{family:14} {size:4} nodes  {total['median_ms']:10.1f} ms  {total['status']}")
    meta = {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "processor": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "repeats": repeats,
        "max_states": config.max_states,
        "timeout_s": config.timeout_s,
        "order_rule": RULE.dsl,
    }
    with open(os.path.splitext(out)[0] + ".meta.json", "w") as f:
        json.dump(meta, f, indent=2)


def main(argv=None):
    p = argparse.ArgumentParser(description="Time every verification check on generated graphs of growing size.")
    p.add_argument("--families", nargs="+", choices=FAMILIES, default=list(FAMILIES))
    p.add_argument("--sizes", nargs="+", type=int, default=list(SIZES))
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--max-states", type=int, default=VerifyConfig.max_states)
    p.add_argument("--timeout", type=float, default=VerifyConfig.timeout_s, help="search time bound, in seconds")
    p.add_argument("--out", default="results/bench_verify.csv")
    args = p.parse_args(argv)
    if min(args.sizes) < 10:
        p.error("sizes must be at least 10")
    config = VerifyConfig(order_rules=(RULE,), max_states=args.max_states, timeout_s=args.timeout)
    run(args.families, args.sizes, config, args.repeats, args.out)
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
