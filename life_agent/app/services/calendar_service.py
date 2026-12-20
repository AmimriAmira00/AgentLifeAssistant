import json
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.database.models import ActivityLog, CalendarEvent
from app.services import sync_queue


def aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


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
    if aware(end_at) <= aware(start_at): raise ValueError("Event end must be after its start.")
    events = db.scalars(select(CalendarEvent).where(CalendarEvent.start_at < end_at, CalendarEvent.end_at > start_at)).all()
    return [e for e in events if e.id != exclude_id]


def create_event(db: Session, title: str, start_at: datetime, end_at: datetime, description: str | None = None, location: str | None = None, allow_conflict: bool = False, source: str = "local", commit: bool = True, is_flexible: bool = True) -> CalendarEvent:
    if not title.strip() or len(title) > 240: raise ValueError("Event title must be 1–240 characters.")
    if start_at.tzinfo is None or end_at.tzinfo is None: raise ValueError("Event start and end must include a timezone.")
    conflicts = check_conflicts(db, start_at, end_at)
    if conflicts and not allow_conflict: raise ValueError("Scheduling conflict with: " + ", ".join(e.title for e in conflicts))
    event = CalendarEvent(title=title.strip(), start_at=start_at, end_at=end_at, description=description, location=location, source=source, is_flexible=is_flexible)
    db.add(event); db.flush()
    db.add(ActivityLog(action="event.created", entity_type="calendar_event", entity_id=str(event.id), detail=event.title))
    if source == "local":
        sync_queue.enqueue(db, "create", event=event, payload=_event_payload(event))
    if commit: db.commit(); db.refresh(event)
    return event


def get_events(db: Session, start: datetime | None = None, end: datetime | None = None) -> list[CalendarEvent]:
    query = select(CalendarEvent).order_by(CalendarEvent.start_at)
    if start is not None: query = query.where(CalendarEvent.start_at >= start)
    if end is not None: query = query.where(CalendarEvent.start_at < end)
    return list(db.scalars(query).all())


def update_event(db: Session, event_id: int, commit: bool = True, **changes) -> CalendarEvent:
    event = db.get(CalendarEvent, event_id)
    if event is None: raise ValueError("Calendar event not found.")
    if event.source != "local": raise ValueError("Google-mirrored events are read-only locally.")
    allowed = {"title", "description", "location", "start_at", "end_at", "is_flexible", "source"}
    for key in allowed:
        if key in changes: setattr(event, key, changes[key])
    start = changes.get("start_at", event.start_at); end = changes.get("end_at", event.end_at)
    if aware(end) <= aware(start): raise ValueError("Event end must be after its start.")
    if check_conflicts(db, start, end, exclude_id=event.id): raise ValueError("Updating this event would create a scheduling conflict.")
    db.add(ActivityLog(action="event.updated", entity_type="calendar_event", entity_id=str(event.id), detail=event.title))
    if event.source == "local":
        sync_queue.enqueue(db, "update", event=event, payload=_event_payload(event))
        event.is_dirty = True
    if commit: db.commit(); db.refresh(event)
    return event


def delete_event(db: Session, event_id: int, commit: bool = True) -> None:
    event = db.get(CalendarEvent, event_id)
    if event is None: raise ValueError("Calendar event not found.")
    if event.source != "local": raise ValueError("Google-mirrored events are read-only locally.")
    db.add(ActivityLog(action="event.deleted", entity_type="calendar_event", entity_id=str(event.id), detail=event.title))
    if event.source == "local":
        sync_queue.enqueue(
            db, "delete", event=event,
            payload=json.dumps({"external_id": event.external_id}),
        )
    db.delete(event)
    if commit: db.commit()


def set_flexible(db: Session, event_id: int, is_flexible: bool) -> CalendarEvent:
    return update_event(db, event_id, is_flexible=is_flexible)
