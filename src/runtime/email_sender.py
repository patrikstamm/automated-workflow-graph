# Real email sender using SMTP (Gmail App Password).
from __future__ import annotations

import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from dotenv import load_dotenv

# Load .env file from project root
_ENV_PATH = Path(__file__).resolve().parent.parent.parent / ".env"
load_dotenv(_ENV_PATH)


def send_real_email(to: str, subject: str, body: str) -> str:
    """Send a real email using Gmail SMTP with an App Password.
    
    Reads from environment variables:
      - SMTP_EMAIL: sender's Gmail address (e.g. sender@gmail.com)
      - SMTP_APP_PASSWORD: 16-character Google App Password
    """
    sender_email = os.getenv("SMTP_EMAIL", "").strip()
    app_password = os.getenv("SMTP_APP_PASSWORD", "").strip().replace(" ", "")

    if not sender_email or not app_password:
        return (
            f"[MOCK FALLBACK] To: {to} | Subject: {subject}\n"
            "  * Note: To send real emails, set SMTP_EMAIL and SMTP_APP_PASSWORD in your .env file."
        )

    msg = MIMEMultipart()
    msg["From"] = sender_email
    msg["To"] = to
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    try:
        # Connect to Gmail SMTP over SSL (port 465)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
            server.login(sender_email, app_password)
            server.sendmail(sender_email, [to], msg.as_string())

        return f"[REAL EMAIL SENT] Successfully sent email to '{to}' with subject '{subject}' via {sender_email}."
    except Exception as e:
        return f"[EMAIL FAILED] Could not send email to '{to}': {e}"
