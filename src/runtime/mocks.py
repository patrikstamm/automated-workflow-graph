# Mock implementations of the office tools (DECISIONS.md section 7).
# Used during LangGraph execution so workflows can run without real API credentials.
from __future__ import annotations

import json
from typing import Any, Callable

# Simulated initial datasets
MOCK_INBOX = [
    {
        "id": "msg_101",
        "from": "manager@company.com",
        "subject": "Urgent: Project Budget Approval",
        "body": "Hi team, please review the Q4 budget figures in the spreadsheet and send me the summary today.",
        "unread": True,
        "labels": ["inbox", "unread"],
    },
    {
        "id": "msg_102",
        "from": "hr@company.com",
        "subject": "Benefits Enrollment Reminder",
        "body": "Annual benefits enrollment closes this Friday. Check your portal for details.",
        "unread": True,
        "labels": ["inbox", "unread"],
    },
    {
        "id": "msg_103",
        "from": "newsletter@techdaily.io",
        "subject": "Tech Daily Digest #482",
        "body": "The latest updates on AI, Python 3.13, and distributed workflows.",
        "unread": False,
        "labels": ["inbox"],
    },
]

MOCK_SHEETS: dict[str, list[list[str]]] = {
    "default": [
        ["Project", "Owner", "Budget", "Spent"],
        ["Workflow Engine", "March", "50000", "12000"],
        ["Evaluation Suite", "Om", "30000", "8500"],
        ["LLM Integration", "Patrick", "40000", "15000"],
    ],
    "budget": [
        ["Category", "Allocated", "Spent", "Remaining"],
        ["Compute", "20000", "5000", "15000"],
        ["APIs", "15000", "6000", "9000"],
        ["Hardware", "10000", "2000", "8000"],
    ],
}

MOCK_CALENDAR = [
    {
        "id": "evt_001",
        "title": "Daily Standup",
        "time": "09:30 AM",
        "date": "2026-11-29",
        "attendees": ["march@company.com", "om@company.com", "patrick@company.com"],
    },
    {
        "id": "evt_002",
        "title": "Senior Project Advisor Sync",
        "time": "02:00 PM",
        "date": "2026-11-29",
        "attendees": ["advisor@university.edu", "march@company.com"],
    },
]


def mock_test_tool(text: str = "") -> str:
    return f"Test tool received: {text}"


def mock_gmail_search(query: str = "") -> list[dict[str, Any]]:
    q = query.lower()
    if "is:unread" in q or "unread" in q:
        return [m for m in MOCK_INBOX if m.get("unread")]
    if query:
        return [m for m in MOCK_INBOX if q in m["subject"].lower() or q in m["body"].lower()]
    return list(MOCK_INBOX)


def mock_gmail_read(email_id: str) -> dict[str, Any]:
    for m in MOCK_INBOX:
        if m["id"] == email_id:
            return dict(m)
    return {"id": email_id, "subject": "Sample Email", "body": "Mock email content.", "from": "sender@test.com"}


def mock_gmail_send(to: str, subject: str, body: str) -> str:
    import os
    from src.runtime.email_sender import send_real_email

    if os.getenv("SMTP_EMAIL") and os.getenv("SMTP_APP_PASSWORD"):
        return send_real_email(to, subject, body)
    return f"[SENT EMAIL (Mock)] To: {to} | Subject: {subject} | Body: {body[:60]}..."


def mock_gmail_draft(to: str = "", subject: str = "", body: str = "") -> str:
    return f"[DRAFT CREATED] To: {to} | Subject: {subject} | Body: {body[:60]}..."


def mock_gmail_label(email_id: str, label: str) -> str:
    return f"[LABEL APPLIED] Added '{label}' to email '{email_id}'"


def mock_sheets_read(sheet: str = "default") -> list[list[str]]:
    key = sheet.lower() if sheet else "default"
    for s_name, rows in MOCK_SHEETS.items():
        if s_name in key:
            return rows
    return MOCK_SHEETS["default"]


def mock_sheets_append(sheet: str, row: Any) -> str:
    row_str = json.dumps(row) if not isinstance(row, str) else row
    return f"[SHEETS APPENDED] Sheet: {sheet} | Row: {row_str}"


def mock_calendar_list(date: str = "") -> list[dict[str, Any]]:
    if date:
        matches = [e for e in MOCK_CALENDAR if e.get("date") == date]
        if matches:
            return matches
    return list(MOCK_CALENDAR)


def mock_calendar_create(title: str, time: str, attendees: Any = None) -> str:
    att_str = json.dumps(attendees) if isinstance(attendees, list) else str(attendees or [])
    return f"[EVENT CREATED] Title: {title} | Time: {time} | Attendees: {att_str}"


def mock_web_search(query: str = "") -> list[dict[str, str]]:
    return [
        {"title": f"Result for '{query}' - Tech Docs", "snippet": f"Detailed documentation and guide for {query}."},
        {"title": f"Latest News on {query}", "snippet": f"Recent developments and benchmarks related to {query}."},
    ]


MOCK_TOOLS: dict[str, Callable[..., Any]] = {
    "test_tool": mock_test_tool,
    "gmail_search": mock_gmail_search,
    "gmail_read": mock_gmail_read,
    "gmail_send": mock_gmail_send,
    "gmail_draft": mock_gmail_draft,
    "gmail_label": mock_gmail_label,
    "sheets_read": mock_sheets_read,
    "sheets_append": mock_sheets_append,
    "calendar_list": mock_calendar_list,
    "calendar_create": mock_calendar_create,
    "web_search": mock_web_search,
}
