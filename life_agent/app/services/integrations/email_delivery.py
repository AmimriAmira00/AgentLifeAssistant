"""Email notification delivery (SMTP) - independent of LLM providers."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from app.config import settings


def is_configured() -> bool:
    return bool(settings.smtp_host and settings.notification_email_from)


def send_email(*, to: str, subject: str, body: str) -> dict:
    if not is_configured():
        raise ValueError("SMTP is not configured. Set SMTP_HOST and NOTIFICATION_EMAIL_FROM in .env.")
    recipient = (to or settings.notification_email_to or "").strip()
    if not recipient:
        raise ValueError("No recipient email configured.")

    msg = EmailMessage()
    msg["From"] = settings.notification_email_from
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_use_tls:
            smtp.starttls()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(msg)
    return {"ok": True, "to": recipient}
