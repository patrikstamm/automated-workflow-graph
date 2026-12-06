# Run our workflow-graph pipeline + LangGraph runtime on WorkBench tasks & sandbox.
#
# Example:
#   doppler run -- docker compose run --rm -e ANTHROPIC_API_KEY -v "E:/march/senoirproject/WorkBench:/workbench" langgraph-app python scripts/run_workbench.py --wb-dir /workbench --provider claude
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.benchmarks.workbench import (  # noqa: E402
    catalog_from_workbench_tools,
    evaluate_workbench_run,
    execute_on_workbench,
    get_workbench_tools,
    load_workbench_tasks,
    make_workbench_request,
)
from src.llm import PROVIDERS  # noqa: E402
from src.pipeline import run_condition_a, run_condition_b  # noqa: E402
from src.verify import VerifyConfig  # noqa: E402

RUNNERS = {"A": run_condition_a, "B": run_condition_b}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Run our workflow-graph pipeline on WorkBench sandbox.")
    p.add_argument("--wb-dir", default="../WorkBench", help="path to WorkBench repository")
    p.add_argument("--tasks", default="../WorkBench/data/custom/six_selected_tasks.csv",
                   help="path to WorkBench tasks CSV")
    p.add_argument("--limit", type=int, default=0, help="max tasks (0 = all)")
    p.add_argument("--provider", choices=PROVIDERS, default="claude")
    p.add_argument("--conditions", nargs="+", choices=["A", "B"], default=["B"])
    p.add_argument("--out", default="results/workbench/six_selected")
    return p.parse_args(argv)


def main() -> int:
    args = parse_args()
    wb_dir = Path(args.wb_dir).resolve()
    tasks = load_workbench_tasks(args.tasks, limit=args.limit or None)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    print(f"WorkBench dir: {wb_dir} | Tasks: {len(tasks)} | Provider: {args.provider}")

    summary = {}
    for cond in args.conditions:
        print(f"\n=== Condition {cond} ===")
        records = []
        correct_count = 0
        side_effect_count = 0

        for i, item in enumerate(tasks, 1):
            wb_tools = get_workbench_tools(wb_dir, item.domains)
            catalog = catalog_from_workbench_tools(wb_tools)
            request = make_workbench_request(item.task, wb_tools)

            run = RUNNERS[cond](request, args.provider, VerifyConfig(), catalog=catalog)
            graph = run.final.graph

            actions: list[str] = []
            exec_err = ""
            if graph is not None and run.status in ("PASS", "INCONCLUSIVE"):
                actions, exec_err = execute_on_workbench(graph, wb_dir, wb_tools, llm_provider=args.provider)
            else:
                exec_err = f"Graph verification {run.status}"

            scores = evaluate_workbench_run(wb_dir, actions, item.ground_truth, exec_err)
            if scores["correct"]:
                correct_count += 1
            if scores["side_effects"]:
                side_effect_count += 1

            rec = {
                "index": item.index,
                "domains": item.domains,
                "task": item.task,
                "graph_status": run.status,
                "repair_rounds": run.repair_rounds,
                "executed_actions": actions,
                "exec_error": exec_err,
                "correct": scores["correct"],
                "side_effects": scores["side_effects"],
                "totals": run.totals(),
            }
            records.append(rec)
            mark = "PASS" if scores["correct"] else ("SIDE_EFFECT" if scores["side_effects"] else "FAIL")
            print(f"  [{i}/{len(tasks)}] {item.domains}: {mark} (graph={run.status}, repairs={run.repair_rounds}) | {item.task[:55]}...")

        (out / f"runs_{cond}.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8"
        )
        n = len(records)
        summary[cond] = {
            "total": n,
            "correct": correct_count,
            "accuracy": round(correct_count / n, 4) if n else 0.0,
            "side_effects": side_effect_count,
            "side_effect_rate": round(side_effect_count / n, 4) if n else 0.0,
            "avg_repair_rounds": round(sum(r["repair_rounds"] for r in records) / n, 2) if n else 0.0,
        }
        print(f"Condition {cond} Summary: Accuracy {correct_count}/{n} ({summary[cond]['accuracy']*100:.2f}%), "
              f"Side Effects {side_effect_count}/{n} ({summary[cond]['side_effect_rate']*100:.2f}%)")

    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nSaved results to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
