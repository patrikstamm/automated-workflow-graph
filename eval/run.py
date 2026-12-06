# Runs benchmark tasks through conditions A and B and grades each final workflow with the oracle
# (DECISIONS.md section 8). Makes real LLM calls, so it costs money unless LLM_CACHE=replay.
#   docker compose run --rm langgraph-app python -m eval.run --tasks linear_01 --repeats 1
#   docker compose run --rm langgraph-app python -m eval.run --providers gemini claude --repeats 3
# Appends one JSON line per run to results/eval_runs.jsonl; runs already in the file are skipped,
# so an interrupted run can be continued with the same command.
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from eval.oracle import grade
from eval.tasks import Task, load_tasks
from src.catalog import TOOLS_BY_NAME
from src.humanprompt import build_request
from src.llm import PROVIDERS
from src.llm.replay import mode as cache_mode
from src.pipeline import run_condition_a, run_condition_b
from src.schema import specs_from_tools

CONDITIONS = {"A": run_condition_a, "B": run_condition_b}


def catalog_for(task: Task):
    return specs_from_tools([TOOLS_BY_NAME[t] for t in task.tools])


def run_one(task: Task, provider: str, condition: str, repeat: int) -> dict:
    catalog = catalog_for(task)
    request = build_request(task.prompt, list(task.tools))
    result = CONDITIONS[condition](request, provider, task.verify_config(), catalog)
    final = result.final
    g = grade(final.draft if not final.format_errors else None, task.answer_key, catalog)
    if final.format_errors:
        g.reasons = [f"not a valid workflow: {final.format_errors[0].message}"]
    return {
        "task": task.id, "category": task.category, "provider": provider, "condition": condition,
        "repeat": repeat, "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "correct": g.correct, "grade_reasons": g.reasons, "grade_runs": g.runs_finished,
        **result.to_dict(),
    }


def _done(out: Path) -> set[tuple]:
    if not out.exists():
        return set()
    with out.open(encoding="utf-8") as f:
        return {(r["task"], r["provider"], r["condition"], r["repeat"]) for r in map(json.loads, f) if r}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Run benchmark tasks through conditions A/B and grade them.")
    p.add_argument("--tasks", nargs="+", metavar="ID", help="task ids (default: all in eval/tasks/)")
    p.add_argument("--providers", nargs="+", choices=PROVIDERS, default=["gemini"])
    p.add_argument("--conditions", nargs="+", choices=list(CONDITIONS), default=list(CONDITIONS))
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--out", default="results/eval_runs.jsonl")
    args = p.parse_args(argv)

    if args.repeats > 1 and cache_mode() != "off":
        print(f"Warning: LLM_CACHE={cache_mode()}, so repeats reuse the same saved answer and are not independent.")
    tasks = load_tasks(args.tasks)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = _done(out)
    skipped = 0

    with out.open("a", encoding="utf-8") as f:
        for task in tasks:
            for provider in args.providers:
                for condition in args.conditions:
                    for repeat in range(1, args.repeats + 1):
                        if (task.id, provider, condition, repeat) in done:
                            continue
                        try:
                            row = run_one(task, provider, condition, repeat)
                        except Exception as e:      # e.g. the provider is overloaded: not saved, retried next time
                            skipped += 1
                            print(f"{task.id:12} {provider:7} {condition} #{repeat}  SKIPPED: "
                                  f"{type(e).__name__}: {str(e)[:120]}")
                            continue
                        f.write(json.dumps(row, ensure_ascii=False) + "\n")
                        f.flush()
                        mark = {True: "CORRECT", False: "WRONG", None: "UNDECIDED"}[row["correct"]]
                        why = f"  ({row['grade_reasons'][0]})" if row["grade_reasons"] else ""
                        print(f"{task.id:12} {provider:7} {condition} #{repeat}  pipeline {row['status']:12} "
                              f"{mark}{why}")
    print(f"Wrote {out}")
    if skipped:
        print(f"{skipped} run(s) failed and were not saved; run the same command again to retry them.")
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
