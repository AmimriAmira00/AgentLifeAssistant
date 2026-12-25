"""Outlook Calendar provider (Microsoft Graph) - scaffold for Phase 2."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from app.services.integrations.base import CalendarRemoteEvent
from app.services.integrations.outlook_provider import _ensure_token, _auth_headers, GRAPH


class OutlookCalendarProvider:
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

    def list_events(self, start: datetime, end: datetime) -> list[CalendarRemoteEvent]:
        params = {
            "startDateTime": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "endDateTime": end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "$top": "100",
        }
        with httpx.Client(timeout=20) as client:
            res = client.get(f"{GRAPH}/me/calendarView", headers=self._headers(), params=params)
            res.raise_for_status()
            data = res.json()
        out = []
        for item in data.get("value", []):
            s = (item.get("start") or {}).get("dateTime")
            e = (item.get("end") or {}).get("dateTime")
            if not s or not e:
                continue
            start_at = datetime.fromisoformat(s.replace("Z", "+00:00"))
            end_at = datetime.fromisoformat(e.replace("Z", "+00:00"))
            out.append(CalendarRemoteEvent(
                provider=self.provider,
                external_id=item.get("id", ""),
                title=item.get("subject") or "(No title)",
                start_at=start_at,
                end_at=end_at,
                description=((item.get("body") or {}).get("content") or None),
                location=((item.get("location") or {}).get("displayName") or None),
                raw={"id": item.get("id"), "webLink": item.get("webLink")},
            ))
        return out

    def create_event(self, event: dict) -> CalendarRemoteEvent:
        payload = {
            "subject": event["title"],
            "body": {"contentType": "Text", "content": event.get("description") or ""},
            "start": {"dateTime": event["start_at"].isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": event["end_at"].isoformat(), "timeZone": "UTC"},
            "location": {"displayName": event.get("location") or ""},
        }
        with httpx.Client(timeout=20) as client:
            res = client.post(f"{GRAPH}/me/events", headers=self._headers(), json=payload)
            res.raise_for_status()
            item = res.json()
        return CalendarRemoteEvent(provider=self.provider, external_id=item.get("id",""), title=item.get("subject",""), start_at=event["start_at"], end_at=event["end_at"])

    def update_event(self, external_id: str, event: dict) -> CalendarRemoteEvent:
        payload = {
            "subject": event["title"],
            "body": {"contentType": "Text", "content": event.get("description") or ""},
            "start": {"dateTime": event["start_at"].isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": event["end_at"].isoformat(), "timeZone": "UTC"},
            "location": {"displayName": event.get("location") or ""},
        }
        with httpx.Client(timeout=20) as client:
            res = client.patch(f"{GRAPH}/me/events/{external_id}", headers=self._headers(), json=payload)
            res.raise_for_status()
            item = res.json()
        return CalendarRemoteEvent(provider=self.provider, external_id=external_id, title=item.get("subject", event["title"]), start_at=event["start_at"], end_at=event["end_at"])

    def delete_event(self, external_id: str) -> None:
        with httpx.Client(timeout=20) as client:
            res = client.delete(f"{GRAPH}/me/events/{external_id}", headers=self._headers())
            if res.status_code not in (204, 200):
                res.raise_for_status()
