"""Minimal CalDAV provider (VEVENT over HTTP). 

Supports basic read/create/update/delete for a single calendar URL.
Designed for Apple iCloud/compatible CalDAV endpoints using app passwords.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
import re

import httpx

from app.services.integrations.base import CalendarRemoteEvent


def _ics_escape(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _ics_unescape(value: str) -> str:
    return (value or "").replace("\\n", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _fold_ics_lines(text: str) -> list[str]:
    # unfold RFC5545 folded lines
    raw = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    for line in raw:
        if not line:
            continue
        if line.startswith((" ", "\t")) and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _parse_dt(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    # formats: 20260101T120000Z or 20260101T120000 or 20260101
    if value.endswith("Z"):
        try:
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except Exception:
            return None
    if "T" in value:
        for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
            try:
                return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
            except Exception:
                pass
        return None
    try:
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _fmt_dt(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def _parse_vevents(ics: str) -> list[dict[str, str]]:
    lines = _fold_ics_lines(ics)
    events = []
    cur = None
    for line in lines:
        if line == "BEGIN:VEVENT":
            cur = {}
            continue
        if line == "END:VEVENT":
            if cur is not None:
                events.append(cur)
            cur = None
            continue
        if cur is None or ":" not in line:
            continue
        left, value = line.split(":", 1)
        key = left.split(";", 1)[0].upper()
        cur[key] = value
    return events


def _to_remote(provider: str, vevent: dict[str, str]) -> CalendarRemoteEvent | None:
    uid = vevent.get("UID")
    start = _parse_dt(vevent.get("DTSTART", ""))
    end = _parse_dt(vevent.get("DTEND", ""))
    if not uid or not start or not end:
        return None
    return CalendarRemoteEvent(
        provider=provider,
        external_id=uid,
        title=_ics_unescape(vevent.get("SUMMARY", "(No title)")) or "(No title)",
        start_at=start,
        end_at=end,
        description=_ics_unescape(vevent.get("DESCRIPTION", "")) or None,
        location=_ics_unescape(vevent.get("LOCATION", "")) or None,
        raw={"uid": uid, "etag": vevent.get("ETAG")},
    )


class CalDAVProvider:
    provider = "caldav"

    def __init__(self, *, url: str, username: str, password: str):
        self.url = (url or "").rstrip("/")
        self.username = username
        self.password = password

    def status(self) -> dict:
        return {"provider": self.provider, "connected": bool(self.url and self.username and self.password), "url": self.url}

    def _client(self):
        return httpx.Client(timeout=25, auth=(self.username, self.password))

    def list_events(self, start: datetime, end: datetime) -> list[CalendarRemoteEvent]:
        # CalDAV REPORT calendar-query
        body = f'''<?xml version="1.0" encoding="UTF-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop>
    <d:getetag />
    <c:calendar-data />
  </d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VEVENT">
        <c:time-range start="{_fmt_dt(start)}" end="{_fmt_dt(end)}" />
      </c:comp-filter>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>'''
        headers = {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"}
        with self._client() as client:
            res = client.request("REPORT", self.url, content=body.encode("utf-8"), headers=headers)
            if res.status_code >= 400:
                # Some servers expect trailing slash or different URL; surface clearly.
                res.raise_for_status()
            xml = res.text
        # Extract calendar-data blocks (simple parsing; no external deps)
        blocks = re.findall(r"<(?:[^:>]+:)?calendar-data[^>]*>(.*?)</(?:[^:>]+:)?calendar-data>", xml, flags=re.DOTALL | re.IGNORECASE)
        out: list[CalendarRemoteEvent] = []
        for block in blocks:
            ics = block.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')
            # Some servers may CDATA-wrap
            ics = ics.replace("<![CDATA[", "").replace("]]>", "")
            for vevent in _parse_vevents(ics):
                ev = _to_remote(self.provider, vevent)
                if ev:
                    out.append(ev)
        # Deduplicate by UID
        seen = set()
        uniq = []
        for ev in out:
            if ev.external_id in seen:
                continue
            seen.add(ev.external_id)
            uniq.append(ev)
        return uniq

    def _event_url(self, external_id: str) -> str:
        safe = external_id.replace("/", "_")
        return f"{self.url}/{safe}.ics"

    def _build_ics(self, *, uid: str, title: str, start_at: datetime, end_at: datetime, description: str | None = None, location: str | None = None) -> str:
        now = _fmt_dt(datetime.now(timezone.utc))
        return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Life Agent//EN\r\nBEGIN:VEVENT\r\n"
                f"UID:{_ics_escape(uid)}\r\nDTSTAMP:{now}\r\nDTSTART:{_fmt_dt(start_at)}\r\nDTEND:{_fmt_dt(end_at)}\r\n"
                f"SUMMARY:{_ics_escape(title)}\r\nDESCRIPTION:{_ics_escape(description or '')}\r\nLOCATION:{_ics_escape(location or '')}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")

    def create_event(self, event: dict) -> CalendarRemoteEvent:
        uid = event.get("external_id") or str(uuid4())
        ics = self._build_ics(uid=uid, title=event["title"], start_at=event["start_at"], end_at=event["end_at"], description=event.get("description"), location=event.get("location"))
        url = self._event_url(uid)
        with self._client() as client:
            res = client.put(url, content=ics.encode("utf-8"), headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
            if res.status_code not in (200, 201, 204):
                # Some servers don't like If-None-Match; retry once.
                res2 = client.put(url, content=ics.encode("utf-8"), headers={"Content-Type": "text/calendar; charset=utf-8"})
                res2.raise_for_status()
        return CalendarRemoteEvent(provider=self.provider, external_id=uid, title=event["title"], start_at=event["start_at"], end_at=event["end_at"], description=event.get("description"), location=event.get("location"), raw={"uid": uid, "url": url})

    def update_event(self, external_id: str, event: dict) -> CalendarRemoteEvent:
        uid = external_id
        ics = self._build_ics(uid=uid, title=event["title"], start_at=event["start_at"], end_at=event["end_at"], description=event.get("description"), location=event.get("location"))
        url = self._event_url(uid)
        with self._client() as client:
            res = client.put(url, content=ics.encode("utf-8"), headers={"Content-Type": "text/calendar; charset=utf-8"})
            res.raise_for_status()
        return CalendarRemoteEvent(provider=self.provider, external_id=uid, title=event["title"], start_at=event["start_at"], end_at=event["end_at"], description=event.get("description"), location=event.get("location"), raw={"uid": uid, "url": url})

    def delete_event(self, external_id: str) -> None:
        url = self._event_url(external_id)
        with self._client() as client:
            res = client.delete(url)
            if res.status_code not in (200, 204, 404):
                res.raise_for_status()
