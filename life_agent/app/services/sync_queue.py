"""Queue of local calendar changes waiting to be pushed to Google Calendar."""

from app.config import settings
from app.database.models import SyncQueue


def enabled() -> bool:
    return settings.google_sync_enabled


def enqueue(db, action: str, event=None, external_id: str | None = None, payload: str | None = None) -> SyncQueue | None:
    if not enabled():
        return None
    if payload is None and event is not None and action in {'create','update'}:
        try:
            from app.services import calendar_service
            payload = calendar_service._event_payload(event)
        except Exception:
            payload = None
    row = SyncQueue(
        action=action,
        event_id=event.id if event is not None else None,
        external_id=external_id or (event.external_id if event is not None else None),
        payload=payload,
    )
    db.add(row)
    return row

