"""Google Calendar provider adapter.

Wraps existing google_sync_service so the rest of the app can use a
provider-independent calendar interface while preserving current behavior.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.services import google_sync_service
from app.services.integrations.base import CalendarRemoteEvent


class GoogleCalendarProvider:
    provider = "google"

    def status(self) -> dict:
        return google_sync_service.status()

    def connect(self, **kwargs) -> dict:
        # Actual connect happens via OAuth URL/callback.
        return {"authorization_url": google_sync_service.authorization_url()}

    def disconnect(self) -> dict:
        return google_sync_service.disconnect()

    def sync(self, db: Session) -> dict:
        return google_sync_service.sync(db)

    # Remote read API (used later by unified calendar services)
    def list_events(self, start: datetime, end: datetime) -> list[CalendarRemoteEvent]:
        # Existing sync pulls into local mirrored rows. For now, keep pull-based model.
        raise NotImplementedError("Use sync()+local mirrored rows for Google in Phase 2 step 1.")
