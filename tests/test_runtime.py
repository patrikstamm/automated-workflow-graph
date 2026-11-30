# Tests for LangGraph runtime export and execution.
import pytest
from src.runtime import MOCK_TOOLS, execute_workflow, export_to_langgraph
from src.schema import WorkflowDraft, normalize
from tests.schema.examples import EMAIL_TRIAGE, LINEAR, PARALLEL


def test_mock_tools():
    # Test Gmail search
    emails = MOCK_TOOLS["gmail_search"](query="is:unread")
    assert len(emails) >= 1
    assert "id" in emails[0]

    # Test Sheets
    rows = MOCK_TOOLS["sheets_read"](sheet="budget")
    assert len(rows) > 0
    append_res = MOCK_TOOLS["sheets_append"](sheet="budget", row=["Q1", "1000"])
    assert "APPENDED" in append_res

    # Test Calendar
    events = MOCK_TOOLS["calendar_list"]()
    assert len(events) >= 1


def test_linear_execution():
    draft = WorkflowDraft.model_validate(LINEAR)
    graph = normalize(draft)

    result = execute_workflow(graph, interactive=False)
    assert "echo" in result.steps_run
    assert result.final_data.get("echoed") == "Test tool received: hello"


def test_parallel_workflow_approved():
    draft = WorkflowDraft.model_validate(PARALLEL)
    graph = normalize(draft)

    # Approve path
    result = execute_workflow(graph, initial_data={"__decision_approve": "approved"}, interactive=False)
    assert "fetch_mail" in result.steps_run
    assert "fetch_events" in result.steps_run
    assert "summarise" in result.steps_run
    assert "approve" in result.steps_run
    assert "send" in result.steps_run
    assert "emails" in result.final_data
    assert "events" in result.final_data
    assert "summary" in result.final_data


def test_parallel_workflow_rejected():
    draft = WorkflowDraft.model_validate(PARALLEL)
    graph = normalize(draft)

    # Reject path: should skip 'send'
    result = execute_workflow(graph, initial_data={"__decision_approve": "rejected"}, interactive=False)
    assert "fetch_mail" in result.steps_run
    assert "fetch_events" in result.steps_run
    assert "summarise" in result.steps_run
    assert "approve" in result.steps_run
    assert "send" not in result.steps_run


def test_router_branching():
    draft = WorkflowDraft.model_validate(EMAIL_TRIAGE)
    graph = normalize(draft)

    # When intent is urgent, router should lead to urgent_handler
    app = export_to_langgraph(graph)
    state = app.invoke({"data": {"__decision_router": "urgent"}, "logs": [], "steps_run": []})
    assert "urgent_handler" in state["steps_run"]
