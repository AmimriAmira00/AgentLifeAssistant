from __future__ import annotations

import json
import secrets
from dataclasses import asdict
from datetime import datetime, timezone
from html import escape
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.schemas import EmailAskRequest, EmailSendRequest, OAuthCode, YahooConnectRequest
from app.config import settings
from app.database.database import get_db
from app.database.models import EmailMessageCache
from app.services import email_qa_service, notification_service
from app.services.inbox_intelligence_service import ensure_suggestions_for_message
from app.services.integrations import gmail_provider, outlook_provider
from app.services.integrations.account_service import (
    SUPPORTED_EMAIL,
    account_status,
    disconnect_account,
    get_account,
    normalize_error_status,
    store_token,
    upsert_account,
)
from app.services.integrations.factory import get_email_provider
from app.services.integrations.registry import get_provider_status
from app.services.integrations.yahoo_provider import YahooMailProvider

router = APIRouter(prefix="/api/integrations/email", tags=["integrations-email"])

_outlook_state: str | None = None
_gmail_send_consent: bool = False
_outlook_send_consent: bool = False


def _message_to_dict(msg) -> dict[str, Any]:
    d = dict(msg.__dict__) if hasattr(msg, "__dict__") else asdict(msg)
    if d.get("received_at"):
        d["received_at"] = d["received_at"].isoformat()
    return d


def _maybe_extract(db: Session, provider: str, item: dict[str, Any]) -> None:
    if notification_service.is_ai_email_processing_enabled(db):
        try:
            ensure_suggestions_for_message(db, provider=provider, message=item)
        except Exception:
            pass


def _callback_page(message: str, ok: bool) -> HTMLResponse:
    color = "#1d6a50" if ok else "#a33"
    return HTMLResponse(
        f"<html><body style='font-family:system-ui;padding:40px;max-width:620px'>"
        f"<h2 style='color:{color}'>{escape(message)}</h2>"
        f"<p><a href='/'>Return to Life Agent</a></p></body></html>"
    )


def _save_outlook_mail_token(db: Session, code: str, state: str | None, include_send: bool) -> Any:
    global _outlook_state
    if state and _outlook_state and state != _outlook_state:
        raise ValueError("Outlook authorization state did not match. Please try connecting again.")
    scopes = outlook_provider.MAIL_SCOPES_READWRITE if include_send else outlook_provider.MAIL_SCOPES_READ
    token = outlook_provider.exchange_code(
        client_id=settings.microsoft_client_id,
        client_secret=settings.microsoft_client_secret,
        tenant=settings.microsoft_tenant,
        redirect_uri=settings.microsoft_mail_redirect_uri,
        code=code,
        scopes=scopes,
    )
    if token.get("expires_in"):
        token["expires_at"] = int(datetime.now(timezone.utc).timestamp()) + int(token["expires_in"])
    profile = {}
    try:
        profile = outlook_provider.get_profile(
            token,
            client_id=settings.microsoft_client_id,
            client_secret=settings.microsoft_client_secret,
            tenant=settings.microsoft_tenant,
        )
    except Exception:
        profile = {}
    email = profile.get("mail") or profile.get("userPrincipalName")
    row = store_token(db, kind="email", provider="outlook", token=token, account_email=email, scopes=scopes, status="connected")
    _outlook_state = None
    return row


@router.get("/{provider}/status")
def email_status(provider: str, db: Session = Depends(get_db)):
    if provider not in SUPPORTED_EMAIL:
        raise HTTPException(400, "Unsupported email provider.")
    return get_provider_status(db, "email", provider)


@router.post("/{provider}/disconnect")
def email_disconnect(provider: str, db: Session = Depends(get_db)):
    if provider not in SUPPORTED_EMAIL:
        raise HTTPException(400, "Unsupported email provider.")
    row = disconnect_account(db, "email", provider)
    return account_status(row, kind="email", provider=provider)


@router.get("/gmail/authorize")
def gmail_authorize(include_send: bool = False):
    global _gmail_send_consent
    _gmail_send_consent = include_send
    try:
        return {
            "authorization_url": gmail_provider.authorization_url(include_send=include_send),
            "provider": "gmail",
            "scopes": gmail_provider._scopes(include_send),
        }
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


def _save_gmail_token(db: Session, code: str, state: str | None) -> Any:
    scopes = gmail_provider._scopes(_gmail_send_consent)
    token = gmail_provider.exchange_code(code, state, include_send=_gmail_send_consent)
    token["scopes"] = scopes
    return store_token(db, kind="email", provider="gmail", token=token, scopes=scopes, status="connected")


@router.post("/gmail/callback")
def gmail_callback(data: OAuthCode, db: Session = Depends(get_db)):
    try:
        row = _save_gmail_token(db, data.code, data.state)
        return account_status(row, kind="email", provider="gmail")
    except Exception as exc:
        upsert_account(db, kind="email", provider="gmail", status=normalize_error_status(exc), last_error=str(exc)[:500])
        raise HTTPException(400, f"Gmail connection failed: {exc}") from exc


@router.get("/gmail/callback", response_class=HTMLResponse)
def gmail_callback_get(code: str | None = None, error: str | None = None, state: str | None = None, db: Session = Depends(get_db)):
    if error or not code:
        return _callback_page(f"Gmail authorization was not completed: {escape(error or 'no code returned')}.", False)
    try:
        _save_gmail_token(db, code, state)
        return _callback_page("Gmail is connected. You can close this tab and return to Settings.", True)
    except Exception as exc:
        upsert_account(db, kind="email", provider="gmail", status=normalize_error_status(exc), last_error=str(exc)[:500])
        return _callback_page(f"Gmail authorization failed: {escape(str(exc))}", False)


@router.get("/outlook/authorize")
def outlook_authorize(include_send: bool = False):
    global _outlook_state, _outlook_send_consent
    if not settings.microsoft_client_id:
        raise HTTPException(400, "Set MICROSOFT_CLIENT_ID (and tenant/redirect URI) before connecting Outlook.")
    _outlook_send_consent = include_send
    scopes = outlook_provider.MAIL_SCOPES_READWRITE if include_send else outlook_provider.MAIL_SCOPES_READ
    _outlook_state = secrets.token_urlsafe(16)
    url = outlook_provider.authorization_url(
        client_id=settings.microsoft_client_id,
        tenant=settings.microsoft_tenant,
        redirect_uri=settings.microsoft_mail_redirect_uri,
        state=_outlook_state,
        scopes=scopes,
    )
    return {"authorization_url": url, "state": _outlook_state, "provider": "outlook", "scopes": scopes}


@router.post("/outlook/callback")
def outlook_callback(data: OAuthCode, db: Session = Depends(get_db)):
    try:
        row = _save_outlook_mail_token(db, data.code, data.state, include_send=_outlook_send_consent)
        return account_status(row, kind="email", provider="outlook")
    except Exception as exc:
        upsert_account(db, kind="email", provider="outlook", status=normalize_error_status(exc), last_error=str(exc)[:500])
        raise HTTPException(400, f"Outlook connection failed: {exc}") from exc


@router.get("/outlook/callback", response_class=HTMLResponse)
def outlook_callback_get(code: str | None = None, error: str | None = None, state: str | None = None, db: Session = Depends(get_db)):
    if error or not code:
        return _callback_page(f"Outlook authorization was not completed: {escape(error or 'no code returned')}.", False)
    try:
        _save_outlook_mail_token(db, code, state, include_send=_outlook_send_consent)
        return _callback_page("Outlook is connected. You can close this tab and return to Settings.", True)
    except Exception as exc:
        upsert_account(db, kind="email", provider="outlook", status=normalize_error_status(exc), last_error=str(exc)[:500])
        return _callback_page(f"Outlook authorization failed: {escape(str(exc))}", False)


@router.post("/yahoo/connect")
def yahoo_connect(data: YahooConnectRequest, db: Session = Depends(get_db)):
    config = data.model_dump()
    try:
        provider = YahooMailProvider(
            email_address=config["email"],
            app_password=config["app_password"],
            imap_host=config["imap_host"],
            imap_port=config["imap_port"],
            smtp_host=config["smtp_host"],
            smtp_port=config["smtp_port"],
        )
        provider.list_messages(limit=1)
        row = upsert_account(db, kind="email", provider="yahoo", account_email=config["email"], status="connected", scopes=["imap.read", "smtp.send"], config=config, last_error=None)
        return account_status(row, kind="email", provider="yahoo")
    except Exception as exc:
        status = normalize_error_status(exc) if "auth" in str(exc).lower() or "login" in str(exc).lower() else "sync_failed"
        upsert_account(db, kind="email", provider="yahoo", account_email=config.get("email"), status=status, config=config, last_error=str(exc)[:500])
        raise HTTPException(400, f"Yahoo Mail connection failed: {exc}") from exc


@router.get("/{provider}/messages")
def list_messages(provider: str, q: str = "", limit: int = Query(20, ge=1, le=50), unread_only: bool = False, db: Session = Depends(get_db)):
    if provider not in SUPPORTED_EMAIL:
        raise HTTPException(400, "Unsupported email provider.")
    try:
        svc = get_email_provider(provider, db)
        messages = svc.list_messages(query=q, limit=limit, unread_only=unread_only)
        result = []
        for m in messages:
            item = _message_to_dict(m)
            result.append(item)
            _maybe_extract(db, provider, item)
        return {"provider": provider, "count": len(result), "messages": result}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        status = normalize_error_status(exc)
        upsert_account(db, kind="email", provider=provider, status=status, last_error=str(exc)[:500])
        raise HTTPException(502 if status == "sync_failed" else 401, f"Failed to fetch messages: {exc}") from exc


@router.get("/{provider}/messages/{message_id}")
def get_message(provider: str, message_id: str, db: Session = Depends(get_db)):
    if provider not in SUPPORTED_EMAIL:
        raise HTTPException(400, "Unsupported email provider.")
    try:
        svc = get_email_provider(provider, db)
        msg = _message_to_dict(svc.get_message(message_id))
        _maybe_extract(db, provider, msg)
        return msg
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        status = normalize_error_status(exc)
        upsert_account(db, kind="email", provider=provider, status=status, last_error=str(exc)[:500])
        raise HTTPException(502 if status == "sync_failed" else 401, f"Failed to fetch message: {exc}") from exc


@router.post("/{provider}/send")
def send_message(provider: str, data: EmailSendRequest, db: Session = Depends(get_db)):
    if provider not in SUPPORTED_EMAIL:
        raise HTTPException(400, "Unsupported email provider.")
    if not notification_service.is_email_send_enabled(db):
        raise HTTPException(403, "Email sending is disabled in Settings. Enable it explicitly before sending.")
    if not data.confirm_send:
        raise HTTPException(400, "Sending requires explicit confirmation. Set confirm_send=true.")
    row = get_account(db, "email", provider)
    if row is None or row.status == "disconnected":
        raise HTTPException(400, f"{provider} is not connected.")
    try:
        svc = get_email_provider(provider, db)
        result = svc.send_message(to=data.to, subject=data.subject, body=data.body)
        return {"ok": True, "provider": provider, "result": result}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        status = normalize_error_status(exc)
        upsert_account(db, kind="email", provider=provider, status=status, last_error=str(exc)[:500])
        raise HTTPException(502 if status == "sync_failed" else 401, f"Failed to send message: {exc}") from exc


@router.post("/{provider}/ask")
def ask_email(provider: str, data: EmailAskRequest, db: Session = Depends(get_db)):
    """Deterministic email Q&A over retrieved messages only (no invented content, no LLM, no sending)."""
    if provider not in SUPPORTED_EMAIL:
        raise HTTPException(400, "Unsupported email provider.")
    try:
        svc = get_email_provider(provider, db)
        return email_qa_service.answer_email_question(
            db,
            provider=provider,
            svc=svc,
            question=data.question,
            query=data.query,
            unread_only=data.unread_only,
            limit=data.limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        status = normalize_error_status(exc)
        upsert_account(db, kind="email", provider=provider, status=status, last_error=str(exc)[:500])
        raise HTTPException(502 if status == "sync_failed" else 401, f"Failed to answer email question: {exc}") from exc
