from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from email.message import EmailMessage as MimeEmail
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from app.config import settings
from app.services.integrations.base import EmailMessage

SCOPES_READ = ["https://www.googleapis.com/auth/gmail.readonly"]
SCOPES_SEND = ["https://www.googleapis.com/auth/gmail.send"]
SCOPES = SCOPES_READ + SCOPES_SEND
_oauth_state: str | None = None
_oauth_code_verifier: str | None = None


def _scopes(include_send: bool = False) -> list[str]:
    return list(SCOPES if include_send else SCOPES_READ)


def _flow(include_send: bool = False) -> Flow:
    redirect = getattr(settings, "google_gmail_redirect_uri", settings.google_redirect_uri)
    config = {
        "installed": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [redirect],
        }
    }
    return Flow.from_client_config(config, scopes=_scopes(include_send), redirect_uri=redirect)


def authorization_url(include_send: bool = False) -> str:
    global _oauth_state, _oauth_code_verifier
    if not (settings.google_client_id and settings.google_client_secret):
        raise ValueError("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET before connecting Gmail.")
    flow = _flow(include_send=include_send)
    url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    _oauth_state = state
    _oauth_code_verifier = getattr(flow, "code_verifier", None)
    return url


def exchange_code(code: str, state: str | None = None, include_send: bool = False) -> dict:
    global _oauth_state, _oauth_code_verifier
    if state is not None and _oauth_state is not None and state != _oauth_state:
        raise ValueError("Gmail authorization state did not match. Please try connecting again.")
    flow = _flow(include_send=include_send)
    if _oauth_code_verifier:
        flow.code_verifier = _oauth_code_verifier
    flow.fetch_token(code=code)
    creds = flow.credentials
    _oauth_state = None
    _oauth_code_verifier = None
    return json.loads(creds.to_json())


def credentials_from_token(token: dict[str, Any], on_refresh=None) -> Credentials:
    scopes = token.get("scopes") or SCOPES
    if isinstance(scopes, str):
        scopes = scopes.split()
    creds = Credentials.from_authorized_user_info(token, scopes)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        if on_refresh:
            refreshed = json.loads(creds.to_json())
            token.update(refreshed)
            on_refresh(refreshed)
    return creds


def _service(token: dict[str, Any], on_refresh=None):
    return build("gmail", "v1", credentials=credentials_from_token(token, on_refresh=on_refresh), cache_discovery=False)


def _header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def _decode_body(payload: dict) -> str:
    data = payload.get("body", {}).get("data")
    if data:
        try:
            return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", errors="replace")
        except Exception:
            return ""
    parts = payload.get("parts") or []
    texts = []
    for part in parts:
        mime = (part.get("mimeType") or "").lower()
        if mime.startswith("text/plain"):
            texts.append(_decode_body(part))
        elif mime.startswith("multipart/"):
            texts.append(_decode_body(part))
    return "\n".join(t for t in texts if t).strip()


def _parse_message(provider: str, msg: dict) -> EmailMessage:
    payload = msg.get("payload", {})
    headers = payload.get("headers", [])
    internal = msg.get("internalDate")
    received_at = None
    if internal:
        try:
            received_at = datetime.fromtimestamp(int(internal) / 1000, tz=timezone.utc)
        except Exception:
            received_at = None
    return EmailMessage(
        provider=provider,
        external_id=msg.get("id", ""),
        sender=_header(headers, "From"),
        subject=_header(headers, "Subject"),
        snippet=msg.get("snippet", ""),
        body_text=_decode_body(payload) or msg.get("snippet", ""),
        received_at=received_at,
        is_unread="UNREAD" in (msg.get("labelIds") or []),
        thread_id=msg.get("threadId"),
        raw={"id": msg.get("id"), "threadId": msg.get("threadId"), "labelIds": msg.get("labelIds", [])},
    )


class GmailProvider:
    provider = "gmail"

    def __init__(self, token: dict[str, Any] | None = None, on_refresh=None):
        self.token = token or {}
        self.on_refresh = on_refresh

    def status(self) -> dict:
        return {"provider": self.provider, "connected": bool(self.token)}

    def list_messages(self, query: str = "", limit: int = 20, unread_only: bool = False) -> list[EmailMessage]:
        q = query.strip()
        if unread_only:
            q = (q + " is:unread").strip()
        svc = _service(self.token, on_refresh=self.on_refresh)
        res = svc.users().messages().list(userId="me", q=q or None, maxResults=max(1, min(limit, 50))).execute()
        out = []
        for item in res.get("messages", []):
            out.append(self.get_message(item["id"]))
        return out

    def get_message(self, external_id: str) -> EmailMessage:
        svc = _service(self.token, on_refresh=self.on_refresh)
        msg = svc.users().messages().get(userId="me", id=external_id, format="full").execute()
        return _parse_message(self.provider, msg)

    def search_messages(self, query: str, limit: int = 20) -> list[EmailMessage]:
        return self.list_messages(query=query, limit=limit)

    def send_message(self, to: str, subject: str, body: str) -> dict:
        svc = _service(self.token, on_refresh=self.on_refresh)
        msg = MimeEmail()
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        sent = svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        return {"ok": True, "id": sent.get("id")}
