from __future__ import annotations

import email
import imaplib
import smtplib
from email.header import decode_header, make_header
from email.message import EmailMessage as MimeEmail
from email.utils import parsedate_to_datetime

from app.services.integrations.base import EmailMessage


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _body_from_msg(msg: email.message.Message) -> str:
    if msg.is_multipart():
        parts = []
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if ctype == "text/plain" and "attachment" not in disp:
                try:
                    parts.append(part.get_content())
                except Exception:
                    payload = part.get_payload(decode=True) or b""
                    charset = part.get_content_charset() or "utf-8"
                    parts.append(payload.decode(charset, errors="replace"))
        return "\n".join(p.strip() for p in parts if p and p.strip()).strip()
    try:
        return str(msg.get_content()).strip()
    except Exception:
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace").strip()


class YahooMailProvider:
    provider = "yahoo"

    def __init__(self, *, email_address: str, app_password: str, imap_host: str, imap_port: int, smtp_host: str, smtp_port: int):
        self.email_address = email_address
        self.app_password = app_password
        self.imap_host = imap_host
        self.imap_port = imap_port
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port

    def _imap(self):
        client = imaplib.IMAP4_SSL(self.imap_host, self.imap_port)
        client.login(self.email_address, self.app_password)
        return client

    def status(self) -> dict:
        return {"provider": self.provider, "connected": bool(self.email_address and self.app_password), "account_email": self.email_address}

    def list_messages(self, query: str = "", limit: int = 20, unread_only: bool = False) -> list[EmailMessage]:
        return self.search_messages(query=query, limit=limit, unread_only=unread_only)

    def search_messages(self, query: str, limit: int = 20, unread_only: bool = False) -> list[EmailMessage]:
        client = self._imap()
        try:
            client.select("INBOX")
            criteria = ["UNSEEN"] if unread_only else ["ALL"]
            # Simple safe query support: subject/from keywords; fallback ALL.
            q = (query or "").strip()
            if q:
                # IMAP search is limited; use SUBJECT contains for a basic provider-independent search.
                criteria = ["UNSEEN", "SUBJECT", f'"{q}"'] if unread_only else ["SUBJECT", f'"{q}"']
            typ, data = client.search(None, *criteria)
            if typ != "OK":
                ids = []
            else:
                ids = (data[0] or b"").split()
            ids = list(reversed(ids))[: max(1, min(limit, 50))]
            out = []
            for msg_id in ids:
                out.append(self.get_message(msg_id.decode("utf-8")))
            return out
        finally:
            try:
                client.logout()
            except Exception:
                pass

    def get_message(self, external_id: str) -> EmailMessage:
        client = self._imap()
        try:
            client.select("INBOX")
            typ, data = client.fetch(external_id, "(RFC822 FLAGS)")
            if typ != "OK" or not data or not isinstance(data[0], tuple):
                raise ValueError("Email message not found.")
            raw = data[0][1]
            flags = data[0][0].decode("utf-8", errors="ignore") if isinstance(data[0][0], (bytes, bytearray)) else ""
            msg = email.message_from_bytes(raw)
            received_at = None
            date_val = msg.get("Date")
            if date_val:
                try:
                    received_at = parsedate_to_datetime(date_val)
                    if received_at.tzinfo is None:
                        from datetime import timezone
                        received_at = received_at.replace(tzinfo=timezone.utc)
                except Exception:
                    received_at = None
            body = _body_from_msg(msg)
            return EmailMessage(
                provider=self.provider,
                external_id=str(external_id),
                sender=_decode(msg.get("From")),
                subject=_decode(msg.get("Subject")),
                snippet=(body[:240] if body else ""),
                body_text=body,
                received_at=received_at,
                is_unread="\\Seen" not in flags,
                raw={"uid": str(external_id)},
            )
        finally:
            try:
                client.logout()
            except Exception:
                pass

    def send_message(self, to: str, subject: str, body: str) -> dict:
        msg = MimeEmail()
        msg["From"] = self.email_address
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(self.email_address, self.app_password)
            smtp.send_message(msg)
        return {"ok": True}
