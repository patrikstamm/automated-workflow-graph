# Adapter for running our workflow-graph pipeline on WorkBench's sandbox & evaluator.
# Keeps WorkBench isolated in its own directory (default: ../WorkBench) without copying its code.
from __future__ import annotations

import ast
import contextlib
import csv
import inspect
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import src as awg_src
from src.humanprompt import UserRequest
from src.runtime.export import export_to_langgraph
from src.schema import ToolSpec, WorkflowGraph


@dataclass(frozen=True)
class WBTask:
    index: int
    domains: list[str]
    task: str
    ground_truth: list[str]


def _ensure_workbench_on_path(wb_dir: Path) -> None:
    wb_str = str(wb_dir.resolve())
    if wb_str not in sys.path:
        sys.path.insert(0, wb_str)
    wb_src = str((wb_dir / "src").resolve())
    if wb_src not in awg_src.__path__:
        awg_src.__path__.append(wb_src)


@contextlib.contextmanager
def _in_dir(path: Path) -> Iterator[None]:
    prev = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(prev)


def load_workbench_tasks(csv_path: str | Path, limit: int | None = None) -> list[WBTask]:
    tasks: list[WBTask] = []
    with open(csv_path, encoding="utf-8") as f:
        for i, row in enumerate(csv.DictReader(f)):
            domains = ast.literal_eval(row["domains"]) if row.get("domains") else []
            gt = ast.literal_eval(row["outcome"]) if row.get("outcome") else []
            tasks.append(WBTask(index=i, domains=domains, task=row["task"], ground_truth=gt))
            if limit is not None and len(tasks) >= limit:
                break
    return tasks


def sanitize_tool_name(wb_name: str) -> str:
    """Convert 'email.delete_email' -> 'email_delete_email' (snake_case for Draft schema)."""
    return wb_name.replace(".", "_")


def _schema_type_to_spec(tp: str) -> str:
    return {"integer": "integer", "number": "number", "boolean": "boolean"}.get(tp, "string")


def _coerce_arg(value: Any, tp: str) -> Any:
    if not isinstance(value, str):
        return value
    s = value.strip()
    if tp == "integer":
        try:
            return int(s)
        except ValueError:
            return s
    if tp == "number":
        try:
            return float(s)
        except ValueError:
            return s
    if tp == "boolean":
        if s.lower() == "true":
            return True
        if s.lower() == "false":
            return False
    return value


def get_workbench_tools(wb_dir: Path, domains: list[str] | None = None) -> list[Any]:
    """Load WorkBench Tool objects for the given domains (or all 26 tools)."""
    _ensure_workbench_on_path(wb_dir)
    from src.tools.toolkits import (
        analytics_toolkit,
        calendar_toolkit,
        company_directory_toolkit,
        customer_relationship_manager_toolkit,
        email_toolkit,
        project_management_toolkit,
    )

    if not domains:
        from src.tools.toolkits import all_tools
        return list(all_tools)

    domain_map = {
        "email": email_toolkit,
        "calendar": calendar_toolkit,
        "analytics": analytics_toolkit,
        "project_management": project_management_toolkit,
        "customer_relationship_manager": customer_relationship_manager_toolkit,
        "crm": customer_relationship_manager_toolkit,
        "company_directory": company_directory_toolkit,
    }
    selected: list[Any] = []
    seen: set[str] = set()
    # Always include company_directory for multi-domain / email lookups (mirrors WorkBench)
    for d in list(domains) + ["company_directory"]:
        for t in domain_map.get(d, []):
            if t.name not in seen:
                seen.add(t.name)
                selected.append(t)
    return selected


def catalog_from_workbench_tools(wb_tools: list[Any]) -> dict[str, ToolSpec]:
    specs: dict[str, ToolSpec] = {}
    for t in wb_tools:
        sname = sanitize_tool_name(t.name)
        params = {p: _schema_type_to_spec(info.get("type", "string")) for p, info in t.args_schema.items()}
        specs[sname] = ToolSpec(name=sname, params=params)
    return specs


def make_workbench_request(task_text: str, wb_tools: list[Any], current_time: str = "2023-11-30 00:00:00") -> UserRequest:
    """Build a UserRequest with WorkBench tool docs and the benchmark's simulated current date."""
    tool_ids: list[str] = []
    docs: dict[str, str] = {}
    for t in wb_tools:
        sname = sanitize_tool_name(t.name)
        tool_ids.append(sname)
        param_parts = []
        for p, info in t.args_schema.items():
            tp = _schema_type_to_spec(info.get("type", "string"))
            if "default" in info:
                param_parts.append(f"{p}: {tp} (optional, default={info['default']!r})")
            else:
                param_parts.append(f"{p}: {tp}")
        doc_line = (t.description or "").strip().splitlines()[0] if t.description else ""
        docs[sname] = f"{sname}({', '.join(param_parts)}): {doc_line}"

    prompt_text = f"Current date/time is {current_time}. Task: {' '.join(task_text.split())}"
    return UserRequest(text=prompt_text, tools=tool_ids, tool_docs=docs)


def execute_on_workbench(
    graph: WorkflowGraph,
    wb_dir: Path,
    wb_tools: list[Any],
    llm_provider: str | None = None,
) -> tuple[list[str], str]:
    """Run a WorkflowGraph on WorkBench's sandbox and return (executed_actions, error_msg)."""
    _ensure_workbench_on_path(wb_dir)
    from src.tools.state import reset_state

    executed_actions: list[str] = []
    tool_map: dict[str, Callable[..., Any]] = {}

    for t in wb_tools:
        sname = sanitize_tool_name(t.name)
        sig = inspect.signature(t.func)

        def make_wrapper(wb_tool=t, func_sig=sig):
            def wrapper(**kwargs: Any) -> Any:
                call_kwargs: dict[str, Any] = {}
                for k, v in kwargs.items():
                    param = func_sig.parameters.get(k)
                    info = wb_tool.args_schema.get(k, {})
                    tp = info.get("type", "string")
                    if v == "" and param is not None and param.default is not inspect.Parameter.empty:
                        continue
                    call_kwargs[k] = _coerce_arg(v, tp)
                arg_str = ", ".join(f"{k}={v!r}" for k, v in call_kwargs.items())
                executed_actions.append(f"{wb_tool.name}.func({arg_str})")
                return wb_tool.func(**call_kwargs)
            return wrapper

        tool_map[sname] = make_wrapper()

    with _in_dir(wb_dir):
        reset_state()
        try:
            app = export_to_langgraph(graph, tool_map=tool_map, llm_provider=llm_provider)
            app.invoke({"data": {}, "logs": [], "steps_run": []})
            return executed_actions, ""
        except Exception as e:
            return executed_actions, f"{type(e).__name__}: {e}"


def evaluate_workbench_run(
    wb_dir: Path,
    predicted_actions: list[str],
    ground_truth_actions: list[str],
    error: str,
) -> dict[str, bool]:
    """Score executed actions using WorkBench's official is_correct & has_side_effects."""
    _ensure_workbench_on_path(wb_dir)
    from src.evals.evaluation import has_side_effects, is_correct

    with _in_dir(wb_dir):
        correct = is_correct(predicted_actions, ground_truth_actions, error)
        side_effects = has_side_effects(predicted_actions, correct)
    return {"correct": bool(correct), "side_effects": bool(side_effects)}
