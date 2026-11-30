# Standalone test script for real email sending via SMTP.
from __future__ import annotations

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# Load .env
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from src.runtime.email_sender import send_real_email


def main():
    sender = os.getenv("SMTP_EMAIL", "").strip()
    password = os.getenv("SMTP_APP_PASSWORD", "").strip()

    print("=" * 55)
    print("         REAL EMAIL SENDER TEST (SMTP)")
    print("=" * 55)

    if not sender or not password:
        print("[!] Missing SMTP credentials in .env file.")
        print("Please add the following to your .env file:")
        print("  SMTP_EMAIL=your_email@gmail.com")
        print("  SMTP_APP_PASSWORD=xxxx xxxx xxxx xxxx\n")
        return

    print(f"Sender: {sender}")
    recipient = input(f"Enter recipient email (default: {sender}): ").strip()
    if not recipient:
        recipient = sender

    subject = "Senior Project - Automated Workflow Graph Test"
    body = (
        "Hello from Automated Workflow Graph!\n\n"
        "This is a real test email sent through LangGraph Runtime using Gmail SMTP.\n"
        "If you see this, your SMTP configuration is 100% working!"
    )

    print(f"\nSending test email to '{recipient}'...")
    result = send_real_email(to=recipient, subject=subject, body=body)
    print(f"\nResult: {result}\n")


if __name__ == "__main__":
    main()
