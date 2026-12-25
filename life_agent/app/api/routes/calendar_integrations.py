from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from html import escape
from sqlalchemy.orm import Session

from app.config import settings
from app.database.database import get_db
from app.api.schemas import CalendarConnectCalDAV, CalendarConnectOutlook, ExternalEventCreate, ExternalEventUpdate
from app.services import calendar_integration_service
from app.services.integrations import outlook_provider
from app.services.integrations.account_service import SUPPORTED_CALENDAR

router = APIRouter(prefix="/api/integrations/calendar", tags=["integrations-calendar"])
_outlook_state: str | None = None


@router.get("/{provider}/status")
def calendar_status(provider: str, db: Session = Depends(get_db)):
    if provider not in SUPPORTED_CALENDAR and provider != "local":
        raise HTTPException(400, "Unsupported calendar provider.")
    from app.services.integrations.registry import get_provider_status
    return get_provider_status(db, "calendar", provider)


@router.post("/{provider}/disconnect")
def calendar_disconnect(provider: str, db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.disconnect_calendar(db, provider)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/outlook/authorize")
def outlook_authorize():
    global _outlook_state
    if not settings.microsoft_client_id:
        raise HTTPException(400, "Set MICROSOFT_CLIENT_ID (and tenant/redirect URI) before connecting Outlook Calendar.")
    import secrets
    _outlook_state = secrets.token_urlsafe(16)
    url = outlook_provider.authorization_url(
        client_id=settings.microsoft_client_id,
        tenant=settings.microsoft_tenant,
        redirect_uri=settings.microsoft_calendar_redirect_uri,
        state=_outlook_state,
        scopes=outlook_provider.CALENDAR_SCOPES_READWRITE,
    )
    return {"authorization_url": url, "state": _outlook_state, "provider": "outlook"}


@router.post("/outlook/callback")
def outlook_callback(data: CalendarConnectOutlook, db: Session = Depends(get_db)):
    global _outlook_state
    try:
        result = calendar_integration_service.connect_outlook_calendar(db, data.code, data.state, expected_state=_outlook_state)
        _outlook_state = None
        return result
    except Exception as exc:
        raise HTTPException(400, f"Outlook Calendar connection failed: {exc}") from exc


@router.get("/outlook/callback", response_class=HTMLResponse)
def outlook_callback_get(code: str | None = None, error: str | None = None, state: str | None = None, db: Session = Depends(get_db)):
    global _outlook_state
    if error or not code:
        message = f"Outlook Calendar authorization was not completed: {escape(error or 'no code returned')}."
        color = "#a33"
    else:
        try:
            calendar_integration_service.connect_outlook_calendar(db, code, state, expected_state=_outlook_state)
            _outlook_state = None
            message = "Outlook Calendar is connected. You can close this tab and return to Settings."
            color = "#1d6a50"
        except Exception as exc:
            message = f"Outlook Calendar authorization failed: {escape(str(exc))}"
            color = "#a33"
    return HTMLResponse(f"<html><body style='font-family:system-ui;padding:40px;max-width:620px'><h2 style='color:{color}'>{escape(message)}</h2><p><a href='/'>Return to Life Agent</a></p></body></html>")


@router.post("/caldav/connect")
def caldav_connect(data: CalendarConnectCalDAV, db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.connect_caldav(db, url=data.url, username=data.username, password=data.password)
    except Exception as exc:
        raise HTTPException(400, f"CalDAV connection failed: {exc}") from exc


@router.post("/{provider}/sync")
def sync_calendar(provider: str, db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.sync_provider_calendar(db, provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Calendar sync failed: {exc}") from exc


@router.get("/{provider}/events")
def list_events(provider: str, start: datetime | None = Query(None), end: datetime | None = Query(None), db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.list_provider_events(db, provider, start=start, end=end)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/{provider}/events")
def create_event(provider: str, data: ExternalEventCreate, db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.create_external_event(db, provider, title=data.title, start_at=data.start_at, end_at=data.end_at, description=data.description, location=data.location)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Calendar create failed: {exc}") from exc


@router.put("/{provider}/events/{external_id}")
def update_event(provider: str, external_id: str, data: ExternalEventUpdate, db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.update_external_event(db, provider, external_id, title=data.title, start_at=data.start_at, end_at=data.end_at, description=data.description, location=data.location)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Calendar update failed: {exc}") from exc


@router.delete("/{provider}/events/{external_id}")
def delete_event(provider: str, external_id: str, db: Session = Depends(get_db)):
    try:
        return calendar_integration_service.delete_external_event(db, provider, external_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Calendar delete failed: {exc}") from exc
