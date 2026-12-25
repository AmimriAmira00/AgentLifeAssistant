import json
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.database.models import ActivityLog, CalendarEvent
from app.services import sync_queue


def aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("Datetime values must include a timezone.")
    return dt.astimezone(timezone.utc)


def _event_payload(event: CalendarEvent) -> str:
    """Snapshot an event so a queued push still works if the local row is deleted first."""
    return json.dumps({
        "title": event.title,
        "description": event.description,
        "location": event.location,
        "start_at": event.start_at.isoformat(),
        "end_at": event.end_at.isoformat(),
    })


def check_conflicts(db: Session, start_at: datetime, end_at: datetime, exclude_id: int | None = None) -> list[CalendarEvent]:
    start_at, end_at = aware(start_at), aware(end_at)
    if end_at <= start_at:
        raise ValueError("Event end must be after its start.")
    events = db.scalars(select(CalendarEvent).where(CalendarEvent.start_at < end_at, CalendarEvent.end_at > start_at)).all()
    return [e for e in events if e.id != exclude_id]


def find_conflicts(db: Session, start_at: datetime, end_at: datetime, exclude_id: int | None = None) -> list[dict]:
    """Deterministic overlap report used by planning/tools (no LLM math)."""
    start_at, end_at = aware(start_at), aware(end_at)
    conflicts = check_conflicts(db, start_at, end_at, exclude_id=exclude_id)
    result = []
    for event in conflicts:
        overlap_start = max(aware(event.start_at), start_at)
        overlap_end = min(aware(event.end_at), end_at)
        result.append({
            "event_id": event.id,
            "title": event.title,
            "start_at": aware(event.start_at).isoformat(),
            "end_at": aware(event.end_at).isoformat(),
            "source": event.source,
            "is_flexible": bool(event.is_flexible),
            "overlap_minutes": max(0, int((overlap_end - overlap_start).total_seconds() // 60)),
        })
    return result


def create_event(db: Session, title: str, start_at: datetime, end_at: datetime, description: str | None = None, location: str | None = None, source: str = "local", is_flexible: bool = True, external_id: str | None = None, external_etag: str | None = None, is_dirty: bool = False, last_synced_at: datetime | None = None) -> CalendarEvent:
    title = (title or "").strip()
    if not title or len(title) > 240:
        raise ValueError("Event title must be 1-240 characters.")
    start_at, end_at = aware(start_at), aware(end_at)
    conflicts = find_conflicts(db, start_at, end_at)
    if conflicts:
        names = ", ".join(c["title"] for c in conflicts[:3])
        raise ValueError(f"Event conflicts with existing event(s): {names}.")
    event = CalendarEvent(
        title=title, description=description, start_at=start_at, end_at=end_at,
        location=location, source=source, is_flexible=is_flexible,
        external_id=external_id, external_etag=external_etag, is_dirty=is_dirty,
        last_synced_at=last_synced_at,
    )
    db.add(event)
    try:
        db.flush()
        db.add(ActivityLog(action="event.created", entity_type="event", entity_id=str(event.id), detail=event.title))
        if event.source == "local":
            sync_queue.enqueue(db, "create", event=event)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(event)
    return event


def get_events(db: Session, start: datetime | None = None, end: datetime | None = None) -> list[CalendarEvent]:
    query = select(CalendarEvent).order_by(CalendarEvent.start_at)
    if start:
        query = query.where(CalendarEvent.end_at > aware(start))
    if end:
        query = query.where(CalendarEvent.start_at < aware(end))
    return list(db.scalars(query).all())


def update_event(db: Session, event_id: int, **changes) -> CalendarEvent:
    event = db.get(CalendarEvent, event_id)
    if event is None:
        raise ValueError("Event not found.")
    if event.source != "local":
        label = "Google Calendar" if event.source == "google" else str(event.source_provider or event.source)
        raise ValueError(f"{label} events are read-only locally. Update them in {label} and sync.")

    previous_external_id = event.external_id
    if "title" in changes and changes["title"] is not None:
        title = changes["title"].strip()
        if not title or len(title) > 240:
            raise ValueError("Event title must be 1-240 characters.")
        event.title = title
    for key in ("description", "location"):
        if key in changes:
            setattr(event, key, changes[key])
    if "start_at" in changes and changes["start_at"] is not None:
        event.start_at = aware(changes["start_at"])
    if "end_at" in changes and changes["end_at"] is not None:
        event.end_at = aware(changes["end_at"])
    if "is_flexible" in changes and changes["is_flexible"] is not None:
        event.is_flexible = bool(changes["is_flexible"])

    conflicts = find_conflicts(db, event.start_at, event.end_at, exclude_id=event.id)
    if conflicts:
        names = ", ".join(c["title"] for c in conflicts[:3])
        raise ValueError(f"Event conflicts with existing event(s): {names}.")

    event.is_dirty = True
    db.add(ActivityLog(action="event.updated", entity_type="event", entity_id=str(event.id), detail=event.title))
    if event.source == "local":
        sync_queue.enqueue(db, "update", event=event, external_id=previous_external_id)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(event)
    return event


def delete_event(db: Session, event_id: int) -> None:
    event = db.get(CalendarEvent, event_id)
    if event is None:
        raise ValueError("Event not found.")
    if event.source != "local":
        label = "Google Calendar" if event.source == "google" else str(event.source_provider or event.source)
        raise ValueError(f"{label} events are read-only locally. Delete them in {label} and sync.")
    db.add(ActivityLog(action="event.deleted", entity_type="event", entity_id=str(event.id), detail=event.title))
    if event.source == "local":
        sync_queue.enqueue(db, "delete", event=event, external_id=event.external_id, payload=_event_payload(event))
    db.delete(event)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
