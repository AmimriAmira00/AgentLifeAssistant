from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.services.integrations.base import EmailMessage

AUTH_BASE = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize"
TOKEN_BASE = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
GRAPH = "https://graph.microsoft.com/v1.0"

MAIL_SCOPES_READ = ["offline_access", "User.Read", "Mail.Read"]
MAIL_SCOPES_READWRITE = ["offline_access", "User.Read", "Mail.Read", "Mail.Send"]
CALENDAR_SCOPES_READ = ["offline_access", "User.Read", "Calendars.Read"]
CALENDAR_SCOPES_READWRITE = ["offline_access", "User.Read", "Calendars.ReadWrite"]
# Backward-compatible default (least-ish for mail read)
SCOPES = MAIL_SCOPES_READ


def authorization_url(*, client_id: str, tenant: str, redirect_uri: str, state: str, scopes: list[str] | None = None) -> str:
    from urllib.parse import urlencode
    q = urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": " ".join(scopes or SCOPES),
        "state": state,
        "prompt": "select_account",
    })
    return AUTH_BASE.format(tenant=tenant) + "?" + q


def exchange_code(*, client_id: str, client_secret: str, tenant: str, redirect_uri: str, code: str, scopes: list[str] | None = None) -> dict[str, Any]:
    data = {
        "client_id": client_id,
        "scope": " ".join(scopes or SCOPES),
        "code": code,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if client_secret:
        data["client_secret"] = client_secret
    with httpx.Client(timeout=20) as client:
        res = client.post(TOKEN_BASE.format(tenant=tenant), data=data)
        res.raise_for_status()
        return res.json()


def refresh_token(*, client_id: str, client_secret: str, tenant: str, refresh: str, scopes: list[str] | None = None) -> dict[str, Any]:
    data = {
        "client_id": client_id,
        "scope": " ".join(scopes or SCOPES),
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }
    if client_secret:
        data["client_secret"] = client_secret
    with httpx.Client(timeout=20) as client:
        res = client.post(TOKEN_BASE.format(tenant=tenant), data=data)
        res.raise_for_status()
        return res.json()


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _ensure_token(token: dict[str, Any], *, client_id: str, client_secret: str, tenant: str, on_refresh=None) -> dict[str, Any]:
    # naive expiry handling
    expires_at = token.get("expires_at")
    now = int(datetime.now(timezone.utc).timestamp())
    if expires_at and int(expires_at) - 60 > now:
        return token
    scopes = token.get("scopes") or SCOPES
    if token.get("refresh_token"):
        new = refresh_token(client_id=client_id, client_secret=client_secret, tenant=tenant, refresh=token["refresh_token"], scopes=scopes)
        new["refresh_token"] = new.get("refresh_token") or token.get("refresh_token")
        if new.get("expires_in"):
            new["expires_at"] = int(datetime.now(timezone.utc).timestamp()) + int(new["expires_in"])
        token.update(new)
        if on_refresh:
            on_refresh(token)
    return token


def get_profile(token: dict[str, Any], *, client_id: str, client_secret: str, tenant: str) -> dict:
    token = _ensure_token(token, client_id=client_id, client_secret=client_secret, tenant=tenant)
    with httpx.Client(timeout=20) as client:
        res = client.get(f"{GRAPH}/me", headers=_auth_headers(token["access_token"]))
        res.raise_for_status()
        return res.json()


class OutlookMailProvider:
    provider = "outlook"

    def __init__(self, token: dict[str, Any] | None = None, *, client_id: str = "", client_secret: str = "", tenant: str = "common", on_refresh=None):
        self.token = token or {}
        self.client_id = client_id
        self.client_secret = client_secret
        self.tenant = tenant
        self.on_refresh = on_refresh

    def _headers(self):
        self.token = _ensure_token(self.token, client_id=self.client_id, client_secret=self.client_secret, tenant=self.tenant, on_refresh=self.on_refresh)
        return _auth_headers(self.token["access_token"])

    def status(self) -> dict:
        return {"provider": self.provider, "connected": bool(self.token.get("access_token"))}

    def list_messages(self, query: str = "", limit: int = 20, unread_only: bool = False) -> list[EmailMessage]:
        return self.search_messages(query=query, limit=limit, unread_only=unread_only)

    def search_messages(self, query: str, limit: int = 20, unread_only: bool = False) -> list[EmailMessage]:
        params = {"$top": str(max(1, min(limit, 50))), "$orderby": "receivedDateTime desc"}
        if query:
            params["$search"] = f'"{query}"'
        if unread_only:
            params["$filter"] = "isRead eq false"
        with httpx.Client(timeout=20) as client:
            res = client.get(f"{GRAPH}/me/messages", headers=self._headers(), params=params)
            res.raise_for_status()
            data = res.json()
        out = []
        for item in data.get("value", []):
            out.append(self._parse(item))
        return out

    def get_message(self, external_id: str) -> EmailMessage:
        with httpx.Client(timeout=20) as client:
            res = client.get(f"{GRAPH}/me/messages/{external_id}", headers=self._headers())
            res.raise_for_status()
            return self._parse(res.json())

    def send_message(self, to: str, subject: str, body: str) -> dict:
        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": "Text", "content": body},
                "toRecipients": [{"emailAddress": {"address": to}}],
            },
            "saveToSentItems": True,
        }
        with httpx.Client(timeout=20) as client:
            res = client.post(f"{GRAPH}/me/sendMail", headers=self._headers(), json=payload)
            if res.status_code not in (200, 202):
                res.raise_for_status()
        return {"ok": True}

    def _parse(self, item: dict) -> EmailMessage:
        received = item.get("receivedDateTime")
        received_at = None
        if received:
            try:
                received_at = datetime.fromisoformat(received.replace("Z", "+00:00"))
            except Exception:
                received_at = None
        body = ((item.get("body") or {}).get("content") or "")
        # Graph can return html; keep as plain-ish text by stripping tags lightly.
        body_text = re.sub("<[^<]+?>", " ", body)
        body_text = re.sub(r"\s+", " ", body_text).strip()
        return EmailMessage(
            provider=self.provider,
            external_id=item.get("id", ""),
            sender=((item.get("from") or {}).get("emailAddress") or {}).get("address", ""),
            subject=item.get("subject") or "",
            snippet=item.get("bodyPreview") or "",
            body_text=body_text or (item.get("bodyPreview") or ""),
            received_at=received_at,
            is_unread=not bool(item.get("isRead")),
            raw={"id": item.get("id"), "webLink": item.get("webLink")},
        )
