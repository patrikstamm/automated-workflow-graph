# LangGraph exporter for normalized WorkflowGraph (DECISIONS.md section 9).
# Converts a WorkflowGraph into a runnable LangGraph StateGraph.
from __future__ import annotations

import json
from typing import Annotated, Any, Callable
from typing_extensions import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from src.runtime.mocks import MOCK_TOOLS
from src.schema.graph import GraphNode, WorkflowGraph


def merge_dicts(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Reducer that merges concurrent dictionary updates from parallel branches."""
    res = dict(a or {})
    res.update(b or {})
    return res


def append_items(a: list[Any], b: list[Any]) -> list[Any]:
    """Reducer that appends log entries from steps."""
    return list(a or []) + list(b or [])


class WorkflowState(TypedDict):
    """Execution state shared across all nodes in the workflow."""
    data: Annotated[dict[str, Any], merge_dicts]
    logs: Annotated[list[str], append_items]
    steps_run: Annotated[list[str], append_items]


def _resolve_arg_value(val: str, state_data: dict[str, Any]) -> Any:
    """Resolve an argument value from literal string or '$var' reference."""
    if isinstance(val, str) and val.startswith("$"):
        var_name = val[1:]
        return state_data.get(var_name, "")
    if isinstance(val, str) and (val.startswith("[") or val.startswith("{")):
        try:
            return json.loads(val)
        except Exception:
            return val
    return val


def _create_tool_handler(node: GraphNode, tool_map: dict[str, Callable[..., Any]]) -> Callable[[WorkflowState], dict[str, Any]]:
    tool_name = node.tools[0] if node.tools else ""
    tool_fn = tool_map.get(tool_name) or MOCK_TOOLS.get(tool_name)

    def tool_node(state: WorkflowState) -> dict[str, Any]:
        data = state.get("data", {})
        # Resolve parameters
        resolved_args = {
            arg_name: _resolve_arg_value(arg_val, data)
            for arg_name, arg_val in node.metadata.args.items()
        }

        if tool_fn is not None:
            try:
                result = tool_fn(**resolved_args)
            except Exception as e:
                result = f"Error executing tool {tool_name}: {e}"
        else:
            result = f"Mock output from {tool_name} with args {resolved_args}"

        # Write outputs to state
        updates: dict[str, Any] = {}
        writes = node.metadata.writes
        if len(writes) == 1:
            updates[writes[0]] = result
        elif len(writes) > 1:
            if isinstance(result, dict):
                for w in writes:
                    updates[w] = result.get(w, result)
            else:
                for w in writes:
                    updates[w] = result

        log_msg = f"✓ Tool [{tool_name}] executed (writes: {writes})"
        return {
            "data": updates,
            "logs": [log_msg],
            "steps_run": [node.id],
        }

    return tool_node


def _create_llm_handler(node: GraphNode, llm_provider: str | None = None) -> Callable[[WorkflowState], dict[str, Any]]:
    task = node.metadata.task or "Process inputs"
    reads = node.metadata.reads
    writes = node.metadata.writes

    def llm_node(state: WorkflowState) -> dict[str, Any]:
        data = state.get("data", {})
        inputs = {k: data.get(k) for k in reads if k in data}

        updates: dict[str, Any] = {}
        if llm_provider is not None and writes:
            from src.llm import call as llm_call

            props = {w: {"type": "string"} for w in writes}
            schema = {
                "type": "object",
                "properties": props,
                "required": list(writes),
                "additionalProperties": False,
            }
            system = (
                "You are executing one step in a workflow. "
                "Read the provided state inputs and return ONLY a JSON object with the exact required keys. "
                "For IDs, emails, dates, or numbers extracted from tool outputs, copy the exact value."
            )
            user_msg = (
                f"Task: {task}\n"
                f"Inputs from previous steps:\n{json.dumps(inputs, default=str, ensure_ascii=False)}\n"
                f"Return JSON with keys: {writes}"
            )
            res = llm_call(llm_provider, system, [{"role": "user", "content": user_msg}], schema=schema)
            try:
                parsed = json.loads(res.text)
                if isinstance(parsed, dict):
                    for w in writes:
                        if w in parsed:
                            updates[w] = parsed[w]
            except Exception:
                for w in writes:
                    updates[w] = res.text
        else:
            # Simulated LLM output based on task and provided inputs
            generated_summary = f"[Summary of {list(inputs.keys())}]: Task '{task}' completed successfully."
            if "classify" in task.lower():
                generated_summary = "urgent" if "urgent" in str(inputs).lower() else "normal"
            elif "summarise" in task.lower() or "summary" in task.lower():
                details = []
                for k, v in inputs.items():
                    if isinstance(v, list):
                        details.append(f"{len(v)} item(s) from {k}")
                    else:
                        details.append(f"{k}")
                generated_summary = f"Executive Summary: Processed {', '.join(details)} for task '{task}'."

            if len(writes) == 1:
                updates[writes[0]] = generated_summary
            elif writes:
                for w in writes:
                    updates[w] = generated_summary

        log_msg = f"★ LLM [{node.id}] processed task: '{task}'"
        return {
            "data": updates,
            "logs": [log_msg],
            "steps_run": [node.id],
        }

    return llm_node


def _create_human_handler(node: GraphNode, human_input_fn: Callable[[str, list[str]], str] | None = None) -> Callable[[WorkflowState], dict[str, Any]]:
    task = node.metadata.task or "Human review required"

    def human_node(state: WorkflowState) -> dict[str, Any]:
        data = state.get("data", {})
        decision_key = f"__decision_{node.id}"

        # If already specified in state data, use it
        if decision_key in data:
            decision = data[decision_key]
        elif human_input_fn is not None:
            decision = human_input_fn(task, [node.id])
        else:
            # Default mock decision is 'approved' or 'yes'
            decision = "approved"

        updates: dict[str, Any] = {decision_key: decision, "decision": decision}
        for w in node.metadata.writes:
            updates[w] = decision

        log_msg = f"👤 Human [{node.id}] decision: '{decision}' for task: '{task}'"
        return {
            "data": updates,
            "logs": [log_msg],
            "steps_run": [node.id],
        }

    return human_node


def _create_router_handler(
    node: GraphNode,
    out_conditions: list[str] | None = None,
    llm_provider: str | None = None,
) -> Callable[[WorkflowState], dict[str, Any]]:
    reads = node.metadata.reads
    conds = out_conditions or []

    def router_node(state: WorkflowState) -> dict[str, Any]:
        data = state.get("data", {})
        decision_key = f"__decision_{node.id}"
        updates: dict[str, Any] = {}

        if decision_key not in data and conds:
            # Check if any read value already matches a condition
            matched = None
            for r in reads:
                val = str(data.get(r, "")).strip()
                if val in conds:
                    matched = val
                    break
            if matched is None and llm_provider is not None:
                from src.llm import call as llm_call

                inputs = {k: data.get(k) for k in reads if k in data}
                schema = {
                    "type": "object",
                    "properties": {"decision": {"type": "string", "enum": conds}},
                    "required": ["decision"],
                    "additionalProperties": False,
                }
                system = "You are a workflow router. Choose the single best branch condition based on the state inputs."
                user_msg = f"Inputs: {json.dumps(inputs, default=str, ensure_ascii=False)}\nChoose one of: {conds}"
                res = llm_call(llm_provider, system, [{"role": "user", "content": user_msg}], schema=schema)
                try:
                    matched = json.loads(res.text).get("decision")
                except Exception:
                    matched = None
            if matched in conds:
                updates[decision_key] = matched

        log_msg = f"⮀ Router [{node.id}] evaluated routing."
        return {
            "data": updates,
            "logs": [log_msg],
            "steps_run": [node.id],
        }

    return router_node


def _create_passthrough_handler(node: GraphNode) -> Callable[[WorkflowState], dict[str, Any]]:
    def passthrough_node(state: WorkflowState) -> dict[str, Any]:
        return {
            "data": {},
            "logs": [f"⇢ Gateway [{node.id}] passed through."],
            "steps_run": [node.id],
        }

    return passthrough_node


def export_to_langgraph(
    graph: WorkflowGraph,
    tool_map: dict[str, Callable[..., Any]] | None = None,
    human_input_fn: Callable[[str, list[str]], str] | None = None,
    llm_provider: str | None = None,
) -> CompiledStateGraph:
    """Compile a normalized WorkflowGraph into a LangGraph CompiledStateGraph."""
    tools = tool_map or MOCK_TOOLS
    builder = StateGraph(WorkflowState)

    # Pre-group outgoing edges by source so routers know their conditions
    edges_by_source: dict[str, list] = {}
    for edge in graph.edges:
        edges_by_source.setdefault(edge.source, []).append(edge)

    # 1. Register all nodes
    for node in graph.nodes:
        if node.kind == "tool":
            handler = _create_tool_handler(node, tools)
        elif node.kind == "llm":
            handler = _create_llm_handler(node, llm_provider=llm_provider)
        elif node.kind == "human":
            handler = _create_human_handler(node, human_input_fn)
        elif node.kind == "router":
            conds = [e.condition for e in edges_by_source.get(node.id, []) if e.condition]
            handler = _create_router_handler(node, out_conditions=conds, llm_provider=llm_provider)
        elif node.kind in ("entry", "exit", "passthrough"):
            handler = _create_passthrough_handler(node)
        else:
            handler = _create_passthrough_handler(node)

        builder.add_node(node.id, handler)

    # 2. Connect Entry (START -> entry_id)
    builder.add_edge(START, graph.entry_id)

    # 3. Wire edges (handling conditional branching)

    for source_id, out_edges in edges_by_source.items():
        conditional_edges = [e for e in out_edges if e.condition]
        if conditional_edges:
            # Build condition map: condition_name -> target_id
            cond_map = {e.condition: e.target for e in conditional_edges}

            def make_router(c_map: dict[str, str], src: str):
                def route(state: WorkflowState) -> str:
                    data = state.get("data", {})
                    # Check decision stored by human or router
                    cand = data.get(f"__decision_{src}") or data.get("decision") or data.get("intent")
                    if cand and cand in c_map:
                        return cand
                    # Fallback to first condition if no exact match
                    return next(iter(c_map.keys()))
                return route

            builder.add_conditional_edges(
                source_id,
                make_router(cond_map, source_id),
                cond_map,
            )
        else:
            for edge in out_edges:
                builder.add_edge(edge.source, edge.target)

    # 4. Connect Exits (exit_ids -> END)
    for exit_id in graph.exit_ids:
        builder.add_edge(exit_id, END)

    return builder.compile()
