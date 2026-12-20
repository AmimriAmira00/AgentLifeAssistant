"""Google Calendar OAuth and manual sync endpoints (single-user local app)."""

from html import escape

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.api.schemas import GoogleCode
from app.database.database import get_db
from app.services import google_sync_service

router = APIRouter(prefix="/api/integrations/google", tags=["integrations"])


def _require_configured() -> None:
    if not google_sync_service.is_configured():
        raise HTTPException(
            400,
            "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env, then restart the app.",
        )


@router.get("/status")
def status():
    return google_sync_service.status()


@router.get("/authorize")
def authorize():
    _require_configured()
    try:
        return {"authorization_url": google_sync_service.authorization_url()}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/callback", response_class=HTMLResponse)
def oauth_callback(code: str | None = None, error: str | None = None, state: str | None = None):
    if error or not code:
        message = f"Google authorization was not completed: {escape(error or 'no code returned')}."
        color = "#a33"
    else:
        try:
            google_sync_service.exchange_code(code, state)
            message = "Google Calendar is connected. You can close this tab and return to Settings."
            color = "#1d6a50"
        except ValueError as exc:
            message = str(exc)
            color = "#a33"
        except Exception as exc:
            message = f"Google authorization failed: {escape(str(exc))}"
            color = "#a33"
    return HTMLResponse(
        f"<html><body style='font-family:system-ui;padding:40px;max-width:620px'>"
        f"<h2 style='color:{color}'>{escape(message)}</h2>"
        "<p><a href='/'>Return to Life Agent</a></p></body></html>"
    )


@router.post("/callback")
def submit_code(data: GoogleCode):
    _require_configured()
    try:
        return google_sync_service.exchange_code(data.code)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"Google authorization failed: {exc}") from exc


@router.post("/disconnect")
def disconnect():
    return google_sync_service.disconnect()


@router.post("/sync")
def sync_now(db: Session = Depends(get_db)):
    try:
        return google_sync_service.sync(db)
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Google Calendar sync failed: {exc}") from exc
