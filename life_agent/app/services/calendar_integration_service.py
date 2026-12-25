from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import ActivityLog, CalendarEvent
from app.services import calendar_service, notification_service
from app.services.integrations.account_service import (
    SUPPORTED_CALENDAR,
    disconnect_account,
    get_account,
    load_config,
    load_token,
    normalize_error_status,
    set_status,
    store_token,
    upsert_account,
)
from app.services.integrations.factory import get_calendar_provider
from app.services.integrations import outlook_provider
from app.services.integrations.caldav_provider import CalDAVProvider


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _norm_status_error(exc: Exception) -> str:
    return normalize_error_status(exc)


def connect_outlook_calendar(db: Session, code: str, state: str | None = None, expected_state: str | None = None) -> dict:
    if state and expected_state and state != expected_state:
        upsert_account(db, kind="calendar", provider="outlook", status="sync_failed", last_error="OAuth state mismatch")
        raise ValueError("Outlook authorization state did not match. Please try connecting again.")
    token = outlook_provider.exchange_code(
        client_id=settings.microsoft_client_id,
        client_secret=settings.microsoft_client_secret,
        tenant=settings.microsoft_tenant,
        redirect_uri=settings.microsoft_calendar_redirect_uri,
        code=code,
        scopes=outlook_provider.CALENDAR_SCOPES_READWRITE,
    )
    if token.get("expires_in"):
        token["expires_at"] = int(datetime.now(timezone.utc).timestamp()) + int(token["expires_in"])
    profile = {}
    try:
        profile = outlook_provider.get_profile(token, client_id=settings.microsoft_client_id, client_secret=settings.microsoft_client_secret, tenant=settings.microsoft_tenant)
    except Exception:
        profile = {}
    email = profile.get("mail") or profile.get("userPrincipalName")
    row = store_token(db, kind="calendar", provider="outlook", token=token, account_email=email, scopes=outlook_provider.CALENDAR_SCOPES_READWRITE, status="connected")
    return {"connected": True, "provider": "outlook", "account_email": row.account_email, "status": row.status}


def connect_caldav(db: Session, *, url: str, username: str, password: str) -> dict:
    provider = CalDAVProvider(url=url, username=username, password=password)
    # Validate by listing a narrow window.
    now = datetime.now(timezone.utc)
    provider.list_events(now - timedelta(days=1), now + timedelta(days=1))
    row = upsert_account(db, kind="calendar", provider="caldav", account_email=username, status="connected", scopes=["caldav"], config={"url": url, "username": username, "password": password}, last_error=None)
    return {"connected": True, "provider": "caldav", "account_email": row.account_email, "status": row.status}


def disconnect_calendar(db: Session, provider: str) -> dict:
    if provider == "google":
        from app.services import google_sync_service
        return google_sync_service.disconnect()
    if provider not in SUPPORTED_CALENDAR:
        raise ValueError("Unsupported calendar provider.")
    disconnect_account(db, "calendar", provider)
    return {"connected": False, "provider": provider, "status": "disconnected"}


def _upsert_remote_event(db: Session, *, provider: str, ev) -> CalendarEvent:
    row = db.scalar(select(CalendarEvent).where(CalendarEvent.source_provider == provider, CalendarEvent.external_id == ev.external_id))
    if row is None:
        row = CalendarEvent(
            title=ev.title,
            description=ev.description,
            location=ev.location,
            start_at=_aware(ev.start_at),
            end_at=_aware(ev.end_at),
            source=provider,
            source_provider=provider,
            external_id=ev.external_id,
            is_flexible=False,
            is_dirty=False,
            last_synced_at=datetime.now(timezone.utc),
        )
        db.add(row)
    else:
        row.title = ev.title
        row.description = ev.description
        row.location = ev.location
        row.start_at = _aware(ev.start_at)
        row.end_at = _aware(ev.end_at)
        row.source = provider
        row.source_provider = provider
        row.is_flexible = False
        row.is_dirty = False
        row.last_synced_at = datetime.now(timezone.utc)
    return row


def sync_provider_calendar(db: Session, provider: str, *, days_back: int = 30, days_ahead: int = 90) -> dict:
    if provider == "local":
        return {"provider": "local", "status": "connected", "synced": 0}
    if provider == "google":
        from app.services import google_sync_service
        return google_sync_service.sync(db)
    if provider not in SUPPORTED_CALENDAR:
        raise ValueError("Unsupported calendar provider.")

    account = get_account(db, "calendar", provider)
    if account is None or account.status == "disconnected":
        raise ValueError(f"{provider} calendar is not connected.")
    set_status(db, "calendar", provider, "synchronizing", last_error=None)
    try:
        svc = get_calendar_provider(provider, db)
        start = datetime.now(timezone.utc) - timedelta(days=days_back)
        end = datetime.now(timezone.utc) + timedelta(days=days_ahead)
        remote = svc.list_events(start, end)
        seen = set()
        for ev in remote:
            if not ev.external_id:
                continue
            seen.add(ev.external_id)
            _upsert_remote_event(db, provider=provider, ev=ev)
        # remove mirrored rows no longer present in window
        existing = db.scalars(select(CalendarEvent).where(CalendarEvent.source_provider == provider)).all()
        removed = 0
        for row in existing:
            if row.external_id and row.external_id not in seen and row.start_at >= start and row.end_at <= end:
                db.delete(row)
                removed += 1
        db.add(ActivityLog(action="calendar.synced", entity_type="integration", entity_id=f"calendar:{provider}", detail=f"pulled={len(remote)} removed={removed}"))
        set_status(db, "calendar", provider, "synchronized", last_error=None, last_sync_at=datetime.now(timezone.utc))
        db.commit()
        return {"ok": True, "provider": provider, "status": "synchronized", "pulled": len(remote), "removed": removed}
    except Exception as exc:
        db.rollback()
        status = _norm_status_error(exc)
        set_status(db, "calendar", provider, status, last_error=str(exc)[:500])
        raise


def list_provider_events(db: Session, provider: str, start: datetime | None = None, end: datetime | None = None) -> list[dict]:
    q = select(CalendarEvent).order_by(CalendarEvent.start_at)
    if provider != "all":
        if provider == "local":
            q = q.where(CalendarEvent.source == "local")
        else:
            q = q.where(CalendarEvent.source_provider == provider)
    if start:
        q = q.where(CalendarEvent.end_at > _aware(start))
    if end:
        q = q.where(CalendarEvent.start_at < _aware(end))
    rows = db.scalars(q).all()
    return [
        {
            "id": e.id,
            "title": e.title,
            "description": e.description,
            "start_at": e.start_at.isoformat(),
            "end_at": e.end_at.isoformat(),
            "location": e.location,
            "source": e.source,
            "source_provider": e.source_provider,
            "external_id": e.external_id,
            "is_flexible": e.is_flexible,
            "is_read_only": e.source != "local",
        }
        for e in rows
    ]


def create_external_event(db: Session, provider: str, *, title: str, start_at: datetime, end_at: datetime, description: str | None = None, location: str | None = None) -> dict:
    if provider not in {"outlook", "caldav"}:
        raise ValueError("External create is supported for outlook/caldav via this endpoint; use existing local/Google flows for others.")
    # Conflict check against all known events first.
    conflicts = calendar_service.find_conflicts(db, start_at, end_at)
    if conflicts:
        names = ", ".join(c["title"] for c in conflicts[:3])
        raise ValueError(f"Event conflicts with existing event(s): {names}.")
    svc = get_calendar_provider(provider, db)
    created = svc.create_event({"title": title, "start_at": _aware(start_at), "end_at": _aware(end_at), "description": description, "location": location})
    row = CalendarEvent(
        title=created.title or title,
        description=description,
        location=location,
        start_at=_aware(start_at),
        end_at=_aware(end_at),
        source=provider,
        source_provider=provider,
        external_id=created.external_id,
        is_flexible=False,
        is_dirty=False,
        last_synced_at=datetime.now(timezone.utc),
    )
    db.add(row)
    db.add(ActivityLog(action="calendar.external_created", entity_type="calendar_event", entity_id=created.external_id or "", detail=f"{provider}:{title}"))
    db.commit(); db.refresh(row)
    return {"ok": True, "provider": provider, "event_id": row.id, "external_id": row.external_id}


def update_external_event(db: Session, provider: str, external_id: str, *, title: str, start_at: datetime, end_at: datetime, description: str | None = None, location: str | None = None) -> dict:
    if provider not in {"outlook", "caldav"}:
        raise ValueError("Unsupported provider for external update.")
    row = db.scalar(select(CalendarEvent).where(CalendarEvent.source_provider == provider, CalendarEvent.external_id == external_id))
    conflicts = calendar_service.find_conflicts(db, start_at, end_at, exclude_id=row.id if row else None)
    if conflicts:
        names = ", ".join(c["title"] for c in conflicts[:3])
        raise ValueError(f"Event conflicts with existing event(s): {names}.")
    svc = get_calendar_provider(provider, db)
    svc.update_event(external_id, {"title": title, "start_at": _aware(start_at), "end_at": _aware(end_at), "description": description, "location": location})
    if row is None:
        row = CalendarEvent(title=title, description=description, location=location, start_at=_aware(start_at), end_at=_aware(end_at), source=provider, source_provider=provider, external_id=external_id, is_flexible=False, is_dirty=False, last_synced_at=datetime.now(timezone.utc))
        db.add(row)
    else:
        row.title = title; row.description = description; row.location = location
        row.start_at = _aware(start_at); row.end_at = _aware(end_at); row.last_synced_at = datetime.now(timezone.utc); row.is_dirty = False
    db.add(ActivityLog(action="calendar.external_updated", entity_type="calendar_event", entity_id=external_id, detail=f"{provider}:{title}"))
    notification_service.notify_schedule_change(db, title=title, change="external_event_updated", when=_aware(start_at).isoformat())
    db.commit(); db.refresh(row)
    return {"ok": True, "provider": provider, "event_id": row.id, "external_id": external_id}


def delete_external_event(db: Session, provider: str, external_id: str) -> dict:
    if provider not in {"outlook", "caldav"}:
        raise ValueError("Unsupported provider for external delete.")
    svc = get_calendar_provider(provider, db)
    svc.delete_event(external_id)
    row = db.scalar(select(CalendarEvent).where(CalendarEvent.source_provider == provider, CalendarEvent.external_id == external_id))
    if row is not None:
        db.delete(row)
    db.add(ActivityLog(action="calendar.external_deleted", entity_type="calendar_event", entity_id=external_id, detail=provider))
    notification_service.notify_schedule_change(db, title=row.title if row else external_id, change="external_event_deleted", when=row.start_at.isoformat() if row and row.start_at else None)
    db.commit()
    return {"ok": True, "provider": provider, "external_id": external_id}
