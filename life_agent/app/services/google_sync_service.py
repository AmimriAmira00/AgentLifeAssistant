"""Google Calendar sync: OAuth consent, local write queue, and mirrored remote events."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.database import SessionLocal
from app.database.models import ActivityLog, CalendarEvent, SyncQueue

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
]

_oauth_state: str | None = None
_oauth_code_verifier: str | None = None


def is_configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def _client_config() -> dict:
    return {
        "installed": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }


def _flow() -> Flow:
    return Flow.from_client_config(_client_config(), scopes=SCOPES, redirect_uri=settings.google_redirect_uri)


def authorization_url() -> str:
    global _oauth_state, _oauth_code_verifier
    if not is_configured():
        raise ValueError("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET before connecting.")
    flow = _flow()
    url, state = flow.authorization_url(access_type="offline", prompt="consent", include_scopes=True)
    _oauth_state = state
    _oauth_code_verifier = getattr(flow, "code_verifier", None)
    return url


def _save(credentials: Credentials) -> None:
    settings.google_token_path.parent.mkdir(parents=True, exist_ok=True)
    settings.google_token_path.write_text(credentials.to_json(), encoding="utf-8")


def exchange_code(code: str, state: str | None = None) -> dict:
    global _oauth_state, _oauth_code_verifier
    if not is_configured():
        raise ValueError("Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET before connecting.")
    if state is not None and _oauth_state is not None and state != _oauth_state:
        raise ValueError("Google authorization state did not match. Please try connecting again.")
    flow = _flow()
    if _oauth_code_verifier:
        flow.code_verifier = _oauth_code_verifier
    flow.fetch_token(code=code)
    _save(flow.credentials)
    _oauth_state = None
    _oauth_code_verifier = None
    return status()


def _credentials() -> Credentials:
    if not settings.google_token_path.exists():
        raise ValueError("Google Calendar is not connected. Use the Connect button in Settings.")
    credentials = Credentials.from_authorized_user_file(str(settings.google_token_path), SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        _save(credentials)
    return credentials


def _service():
    return build("calendar", "v3", credentials=_credentials(), cache_discovery=False)


def status() -> dict:
    connected = settings.google_token_path.exists()
    return {
        "connected": connected,
        "configured": is_configured(),
        "enabled": settings.google_sync_enabled,
        "calendar_id": settings.google_calendar_id,
        "redirect_uri": settings.google_redirect_uri,
    }


def disconnect() -> dict:
    if settings.google_token_path.exists():
        settings.google_token_path.unlink()
    return status()


def _parse(value: dict | None) -> datetime | None:
    if not value:
        return None
    if "dateTime" in value:
        parsed = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    if "date" in value:
        return datetime.combine(date.fromisoformat(value["date"]), time.min, tzinfo=ZoneInfo(settings.timezone))
    return None


def _body(event: CalendarEvent) -> dict:
    return {
        "summary": event.title,
        "description": event.description or "",
        "location": event.location or "",
        "start": {"dateTime": event.start_at.isoformat()},
        "end": {"dateTime": event.end_at.isoformat()},
    }


def _body_from_payload(payload: str) -> dict:
    data = json.loads(payload)
    return {
        "summary": data["title"],
        "description": data.get("description") or "",
        "location": data.get("location") or "",
        "start": {"dateTime": data["start_at"]},
        "end": {"dateTime": data["end_at"]},
    }


def pull(db: Session) -> int:
    """Mirror remote events into local rows keyed by external_id."""
    service = _service()
    time_min = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat().replace("+00:00", "Z")
    items: list[dict] = []
    page_token = None
    while True:
        result = service.events().list(
            calendarId=settings.google_calendar_id, maxResults=500, singleEvents=True,
            timeMin=time_min, pageToken=page_token,
        ).execute()
        items.extend(result.get("items", []))
        page_token = result.get("nextPageToken")
        if not page_token:
            break

    now = datetime.now(timezone.utc)
    changed = 0
    for item in items:
        external_id = item.get("id")
        if not external_id:
            continue
        row = db.scalar(select(CalendarEvent).where(CalendarEvent.external_id == external_id))
        if item.get("status") == "cancelled":
            if row is not None:
                db.delete(row); changed += 1
            continue
        start, end = _parse(item.get("start")), _parse(item.get("end"))
        if start is None or end is None:
            continue
        if row is None:
            db.add(CalendarEvent(
                title=item.get("summary") or "(No title)",
                description=item.get("description"),
                location=item.get("location"),
                start_at=start, end_at=end,
                source="google", external_id=external_id,
                external_etag=item.get("etag"), is_flexible=False,
                is_dirty=False, last_synced_at=now,
            ))
        else:
            row.title = item.get("summary") or row.title
            row.description = item.get("description")
            row.location = item.get("location")
            row.start_at, row.end_at = start, end
            row.source = "google"
            row.external_etag = item.get("etag")
            row.is_flexible = False
            row.is_dirty = False
            row.last_synced_at = now
        changed += 1
    db.add(ActivityLog(action="calendar.pulled", entity_type="integration", entity_id="google", detail=f"{changed} events"))
    db.commit()
    return changed


def push(db: Session) -> int:
    """Drain the local change queue into Google Calendar."""
    service = _service()
    rows = db.scalars(
        select(SyncQueue).where(SyncQueue.status == "pending").order_by(SyncQueue.id)
    ).all()
    now = datetime.now(timezone.utc)
    completed = 0
    for row in rows:
        try:
            event = db.get(CalendarEvent, row.event_id) if row.event_id else None
            if row.action in {"create", "update"}:
                if event is None:
                    if row.action != "create" or not row.payload:
                        row.status = "done"
                        continue
                    # The local event was deleted before its first push. Use the
                    # queued snapshot so the remote create still happens.
                    remote = service.events().insert(
                        calendarId=settings.google_calendar_id,
                        body=_body_from_payload(row.payload),
                    ).execute()
                    for queued in db.scalars(
                        select(SyncQueue).where(
                            SyncQueue.event_id == row.event_id,
                            SyncQueue.action == "delete",
                            SyncQueue.external_id.is_(None),
                        )
                    ).all():
                        queued.external_id = remote.get("id")
                    row.status = "done"
                    db.add(ActivityLog(
                        action="calendar.pushed", entity_type="integration",
                        entity_id=str(row.event_id or ""), detail="create-from-queue",
                    ))
                    completed += 1
                    continue
                if event.external_id:
                    remote = service.events().patch(
                        calendarId=settings.google_calendar_id, eventId=event.external_id, body=_body(event)
                    ).execute()
                else:
                    body = _body_from_payload(row.payload) if row.payload else _body(event)
                    remote = service.events().insert(
                        calendarId=settings.google_calendar_id, body=body
                    ).execute()
                    event.external_id = remote.get("id")
                    # A queued delete may have been created before the first push;
                    # give it the new remote ID so it can remove the event later.
                    for queued in db.scalars(
                        select(SyncQueue).where(
                            SyncQueue.event_id == event.id,
                            SyncQueue.action == "delete",
                            SyncQueue.external_id.is_(None),
                        )
                    ).all():
                        queued.external_id = event.external_id
                event.external_etag = remote.get("etag")
                event.last_synced_at = now
                event.is_dirty = False
            elif row.action == "delete" and row.external_id:
                service.events().delete(calendarId=settings.google_calendar_id, eventId=row.external_id).execute()
            row.status = "done"
            db.add(ActivityLog(
                action="calendar.pushed", entity_type="integration",
                entity_id=str(row.event_id or row.external_id or ""), detail=row.action,
            ))
            completed += 1
        except Exception as exc:
            row.status = "failed"
            row.detail = str(exc)[:500]
    db.commit()
    return completed


def sync(db: Session) -> dict:
    return {"pushed": push(db), "pulled": pull(db)}


def _poll() -> None:
    db = SessionLocal()
    try:
        sync(db)
    except Exception:
        pass  # Connectivity problems are retried on the next poll.
    finally:
        db.close()


def start_polling(scheduler) -> None:
    if not settings.google_sync_enabled or not is_configured():
        return
    from apscheduler.triggers.interval import IntervalTrigger
    scheduler.add_job(
        _poll, IntervalTrigger(seconds=settings.google_sync_poll_seconds),
        id="google-calendar-sync", replace_existing=True,
    )
