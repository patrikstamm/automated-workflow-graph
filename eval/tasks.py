# Benchmark tasks (DECISIONS.md section 8). One JSON file per task in eval/tasks/.
# Each task has two parts:
#   "verify":     what the prompt itself states. Given to condition B's verifier.
#   "answer_key": what the oracle grades against. Never passed to the pipeline.
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from eval.oracle import AnswerKey
from src.catalog import TOOLS_BY_NAME
from src.verify import OrderRule, VerifyConfig

TASK_DIR = Path(__file__).resolve().parent / "tasks"
CATEGORIES = ("linear", "choice", "parallel", "loop", "human", "trap")
VERIFY_FIELDS = {"require_human", "sensitive_tools", "order_rules", "inputs"}


@dataclass(frozen=True)
class Task:
    id: str
    category: str
    prompt: str
    tools: tuple[str, ...]
    verify: dict
    answer_key: AnswerKey

    def verify_config(self) -> VerifyConfig:
        v = self.verify
        return VerifyConfig(
            require_human=v.get("require_human", False),
            sensitive_tools=frozenset(v.get("sensitive_tools", ())),
            order_rules=tuple(OrderRule(r["id"], r["dsl"]) for r in v.get("order_rules", ())),
            inputs=frozenset(v.get("inputs", ())),
        )


def load_task(path: Path) -> Task:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    where = Path(path).name
    if set(d) != {"id", "category", "prompt", "tools", "verify", "answer_key"}:
        raise ValueError(f"{where}: needs exactly id, category, prompt, tools, verify, answer_key")
    if d["id"] != Path(path).stem:
        raise ValueError(f"{where}: id must match the file name")
    if d["category"] not in CATEGORIES:
        raise ValueError(f"{where}: unknown category {d['category']}")
    unknown_tools = [t for t in d["tools"] if t not in TOOLS_BY_NAME]
    if unknown_tools:
        raise ValueError(f"{where}: unknown tools {unknown_tools}")
    if set(d["verify"]) - VERIFY_FIELDS:
        raise ValueError(f"{where}: unknown verify fields {sorted(set(d['verify']) - VERIFY_FIELDS)}")
    key = AnswerKey.from_dict(d["answer_key"])

    # Every name in the answer key must be a tool the task offers, or "human".
    named = {*key.must_use, *key.every_run, *(x for pair in key.order + key.not_together for x in pair)}
    stray = sorted(named - set(d["tools"]) - {"human"})
    if stray:
        raise ValueError(f"{where}: answer key names {stray}, which the task does not offer")
    return Task(d["id"], d["category"], d["prompt"], tuple(d["tools"]), d["verify"], key)


def load_tasks(ids: list[str] | None = None, task_dir: Path = TASK_DIR) -> list[Task]:
    tasks = [load_task(p) for p in sorted(Path(task_dir).glob("*.json"))]
    if ids:
        missing = set(ids) - {t.id for t in tasks}
        if missing:
            raise ValueError(f"unknown task ids: {', '.join(sorted(missing))}")
        tasks = [t for t in tasks if t.id in ids]
    return tasks
