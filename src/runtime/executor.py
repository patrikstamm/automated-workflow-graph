# Workflow Runtime Executor for LangGraph (DECISIONS.md section 9).
# Runs compiled workflow graphs with interactive streaming logs and state inspection.
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from src.runtime.export import WorkflowState, export_to_langgraph
from src.runtime.mocks import MOCK_TOOLS
from src.schema.graph import WorkflowGraph


@dataclass
class ExecutionResult:
    graph_name: str
    steps_run: list[str]
    logs: list[str]
    final_data: dict[str, Any]
    duration_ms: float

    def print_summary(self):
        print("\n" + "=" * 55)
        print(f"       LANGGRAPH EXECUTION REPORT: {self.graph_name}")
        print("=" * 55)
        print(f"Total Steps Executed: {len(self.steps_run)}")
        print(f"Path: {' -> '.join(self.steps_run)}")
        print(f"Duration: {self.duration_ms:.2f} ms\n")
        print("--- Final State Data ---")
        for k, v in self.final_data.items():
            if k.startswith("__"):
                continue
            v_str = str(v)
            if len(v_str) > 80:
                v_str = v_str[:77] + "..."
            print(f"  • {k}: {v_str}")
        print("=" * 55 + "\n")


def execute_workflow(
    graph: WorkflowGraph,
    initial_data: dict[str, Any] | None = None,
    tool_map: dict[str, Callable[..., Any]] | None = None,
    interactive: bool = True,
) -> ExecutionResult:
    """Execute a WorkflowGraph in LangGraph with live streaming logs."""
    start_time = time.perf_counter()

    # Interactive human input handler
    def human_prompt(task: str, node_ids: list[str]) -> str:
        node_id = node_ids[0] if node_ids else "human"
        if not interactive:
            return "approved"

        # Determine available conditions from outgoing edges if possible
        conditions = [e.condition for e in graph.edges if e.source == node_id and e.condition]
        cond_hint = f" [{'/'.join(conditions)}]" if conditions else " [approved/rejected]"
        default_val = conditions[0] if conditions else "approved"

        print(f"\n[👤 HUMAN-IN-THE-LOOP] Node '{node_id}': {task}")
        try:
            choice = input(f"  Enter choice{cond_hint} (default: {default_val}): ").strip()
        except (EOFError, KeyboardInterrupt):
            choice = default_val

        return choice if choice else default_val

    app = export_to_langgraph(
        graph,
        tool_map=tool_map or MOCK_TOOLS,
        human_input_fn=human_prompt,
    )

    initial_state: WorkflowState = {
        "data": dict(initial_data or {}),
        "logs": [],
        "steps_run": [],
    }

    print("\n" + "-" * 55)
    print(f"🚀 Starting LangGraph execution for '{graph.name}'...")
    print("-" * 55)

    all_steps: list[str] = []
    all_logs: list[str] = []
    latest_state: dict[str, Any] = dict(initial_data or {})

    # Stream execution step by step
    for step_output in app.stream(initial_state, stream_mode="updates"):
        for node_id, updates in step_output.items():
            all_steps.append(node_id)
            node_logs = updates.get("logs", [])
            all_logs.extend(node_logs)

            # Update latest state data
            data_updates = updates.get("data", {})
            latest_state.update(data_updates)

            # Print node execution status
            for log in node_logs:
                print(f"  {log}")

            # Show data updates if any
            clean_updates = {k: v for k, v in data_updates.items() if not k.startswith("__")}
            if clean_updates:
                preview = ", ".join(f"{k}={str(v)[:30]}" for k, v in clean_updates.items())
                print(f"    └─ State updated: {preview}")

    elapsed_ms = (time.perf_counter() - start_time) * 1000

    result = ExecutionResult(
        graph_name=graph.name,
        steps_run=all_steps,
        logs=all_logs,
        final_data=latest_state,
        duration_ms=elapsed_ms,
    )
    result.print_summary()
    return result
