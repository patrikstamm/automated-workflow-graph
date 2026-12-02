# Run conditions A and/or B on TaskBench examples and score them (src/benchmarks/taskbench.py).
#
#   docker compose run --rm langgraph-app python scripts/run_taskbench.py --limit 50
#
# Needs the TaskBench domain folder (tool_desc.json and data.json) under --data-dir; missing files are
# downloaded from TaskBench's GitHub repo on the first run (about 9 MB; --no-download to turn off).
# Writes to --out:
#   predictions_<A|B>.jsonl  one {"id", "result": {task_steps, task_nodes, task_links}} per example
#   runs_<A|B>.jsonl         status, repair rounds, tokens and verdicts per example
#   metrics.json             node / link / argument F1 per condition, overall and per type
# Re-running with the same --out skips examples that already have a prediction, so a stopped run
# can continue without paying for the finished examples again.
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.generation.generate as gen_module  # noqa: E402
from src.benchmarks.taskbench import (  # noqa: E402
    answer_to_draft, catalog_from_tools, draft_to_prediction, ensure_data, invalid_reason, keep_scored_args,
    load_examples,
    load_tools, make_request, score, to_our_tools,
)
from src.catalog import TOOLS  # noqa: E402
from src.humanprompt import build_request  # noqa: E402
from src.llm import PROVIDERS, LLMResult  # noqa: E402
from src.schema import specs_from_tools  # noqa: E402
from src.pipeline import run_condition_a, run_condition_b  # noqa: E402
from src.verify import VerifyConfig  # noqa: E402

RUNNERS = {"A": run_condition_a, "B": run_condition_b}
DATA_URL = "https://github.com/microsoft/JARVIS/tree/main/taskbench/data_dailylifeapis"


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Run our pipeline on TaskBench and score it.")
    p.add_argument("--data-dir", default="data/taskbench/data_dailylifeapis",
                   help="folder with tool_desc.json and data.json")
    p.add_argument("--limit", type=int, default=50, help="number of examples (0 = all)")
    p.add_argument("--types", nargs="+", choices=["single", "chain", "dag"], help="only these example types")
    p.add_argument("--provider", choices=[*PROVIDERS, "fake"], default="gemini",
                   help="fake: no API call; the 'LLM' answers with the correct answer written as our workflow, "
                        "which then goes through the real checks, conversion and scoring (expect scores near 1.0)")
    p.add_argument("--conditions", nargs="+", choices=["A", "B"], default=["A", "B"])
    p.add_argument("--tools", choices=["taskbench", "ours"], default="taskbench",
                   help="taskbench: offer TaskBench's 40 tools; ours: offer src/catalog.py and use only examples "
                        "whose tools all have a counterpart there (OUR_TOOLS in src/benchmarks/taskbench.py)")
    p.add_argument("--out", help="default: results/taskbench/dailylifeapis[_ours]")
    p.add_argument("--no-download", action="store_true",
                   help="do not download missing data files from TaskBench's GitHub repo")
    p.add_argument("--keep-invalid", action="store_true",
                   help="also run examples whose answer uses a tool missing from tool_desc.json or is malformed")
    return p.parse_args(argv)


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run_condition(cond, examples, tools, catalog, provider, out: Path, ours: bool = False) -> None:
    pred_path, runs_path = out / f"predictions_{cond}.jsonl", out / f"runs_{cond}.jsonl"
    done = {r["id"] for r in read_jsonl(pred_path)}
    todo = [ex for ex in examples if ex.id not in done]
    print(f"\nCondition {cond}: {len(todo)} to run, {len(done & {ex.id for ex in examples})} already done")

    real_call = gen_module.call
    for i, ex in enumerate(todo, 1):
        if provider == "fake":   # answer with the correct answer, without an API call
            answer = json.dumps(answer_to_draft(ex, specs_from_tools(TOOLS) if ours else catalog))
            gen_module.call = lambda prov, system, messages, schema=None, _a=answer: LLMResult(
                text=_a, input_tokens=0, output_tokens=0, thinking_tokens=0, seconds=0.0,
                stop_reason="STOP", provider="fake", model="correct-answer")
        try:
            if ours:   # our catalog tools, default catalog
                run = RUNNERS[cond](build_request(ex.instruction), provider, VerifyConfig())
                pred = keep_scored_args(draft_to_prediction(run.final.draft))
            else:
                run = RUNNERS[cond](make_request(ex.instruction, tools), provider, VerifyConfig(), catalog=catalog)
                pred = draft_to_prediction(run.final.draft)
            log = {"id": ex.id, "type": ex.type, "status": run.status, "repair_rounds": run.repair_rounds,
                   "verdicts": [r.verdict for r in run.rounds], "totals": run.totals()}
        except Exception as e:  # e.g. provider overloaded; one bad example must not stop a long paid run
            # No prediction is written, so the next run with the same --out tries this example again.
            log = {"id": ex.id, "type": ex.type, "status": "ERROR", "error": f"{type(e).__name__}: {e}"[:300]}
            pred = None
        if pred is not None:
            with pred_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"id": ex.id, "result": pred}) + "\n")
        with runs_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(log) + "\n")
        print(f"  [{i}/{len(todo)}] {ex.id} ({ex.type}): {log['status']}")
    gen_module.call = real_call


def summarize(cond, examples, out: Path) -> dict:
    ids = {ex.id for ex in examples}
    preds = {r["id"]: r["result"] for r in read_jsonl(out / f"predictions_{cond}.jsonl") if r["id"] in ids}
    latest = {r["id"]: r for r in read_jsonl(out / f"runs_{cond}.jsonl") if r["id"] in ids}   # last attempt wins
    runs = list(latest.values())
    totals = Counter()
    for r in runs:
        totals.update(r.get("totals", {}))
    # Only examples with an answer are scored; errors (e.g. provider overloaded) are counted in status.
    return {
        "scores": score([ex for ex in examples if ex.id in preds], preds),
        "status": dict(Counter(r["status"] for r in runs)),
        "avg_repair_rounds": round(sum(r.get("repair_rounds", 0) for r in runs) / len(runs), 2) if runs else 0,
        "totals": {k: round(v, 2) for k, v in totals.items()},
    }


def print_table(metrics: dict) -> None:
    fmt = lambda v, w: f"{'n/a':>{w}}" if v is None else f"{v:>{w}.3f}"   # n/a: nothing to score
    print(f"\n{'cond':<5}{'type':<9}{'n':>4}{'node F1':>9}{'link F1':>9}{'arg F1':>8}{'value F1':>10}")
    for cond, m in metrics.items():
        for group, s in m["scores"].items():
            print(f"{cond:<5}{group:<9}{s['examples']:>4}{fmt(s['node']['f1'], 9)}{fmt(s['link']['f1'], 9)}"
                  f"{fmt(s['arg_name']['f1'], 8)}{fmt(s['arg_value']['f1'], 10)}")
    for cond, m in metrics.items():
        print(f"{cond}: status {m['status']}, avg repair rounds {m['avg_repair_rounds']}, "
              f"tokens in/out {m['totals'].get('input_tokens', 0):.0f}/{m['totals'].get('output_tokens', 0):.0f}")


def main(argv=None):
    args = parse_args(argv)
    ours = args.tools == "ours"
    data_dir = Path(args.data_dir)
    out = Path(args.out or ("results/taskbench/dailylifeapis" + ("_ours" if ours else "")))
    if not args.no_download:
        try:
            ensure_data(data_dir)
        except OSError as e:   # no internet, GitHub down, ...
            print(f"Download failed: {e}")
    for name in ("tool_desc.json", "data.json"):
        if not (data_dir / name).exists():
            sys.exit(f"Missing {data_dir / name}. Download tool_desc.json and data.json from\n  {DATA_URL}\n"
                     f"into {data_dir}/ (data.json is about 9 MB).")
    out.mkdir(parents=True, exist_ok=True)

    tools = load_tools(data_dir / "tool_desc.json")
    catalog = catalog_from_tools(tools)
    examples = load_examples(data_dir / "data.json", types=set(args.types) if args.types else None)
    dropped = Counter()
    if not args.keep_invalid:
        kept = []
        for ex in examples:
            reason = invalid_reason(ex, catalog)
            if reason:
                dropped[" ".join(reason.split()[:2])] += 1     # e.g. "unknown tool"
            else:
                kept.append(ex)
        examples = kept
    if ours:
        mapped = [to_our_tools(ex) for ex in examples]
        dropped["no counterpart in our tools"] = sum(m is None for m in mapped)
        examples = [m for m in mapped if m is not None]
    if args.limit:
        examples = examples[:args.limit]
    print(f"{'our catalog' if ours else f'{len(tools)} TaskBench'} tools, {len(examples)} examples, "
          f"provider {args.provider}" + (f" (skipped: {dict(dropped)})" if dropped else ""))

    for cond in args.conditions:
        run_condition(cond, examples, tools, catalog, args.provider, out, ours)

    metrics = {cond: summarize(cond, examples, out) for cond in args.conditions}
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print_table(metrics)
    print(f"\nSaved to {out}")


if __name__ == "__main__":
    main()
