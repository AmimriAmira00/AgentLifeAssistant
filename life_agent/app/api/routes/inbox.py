from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.database.models import EmailMessageCache, InboxSuggestion
from app.services.inbox_intelligence_service import list_suggestions, accept_suggestion, reject_suggestion


def _parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return None

router = APIRouter(prefix="/api/inbox", tags=["inbox"])


def _to_dict(row: InboxSuggestion) -> dict:
    return {
        "id": row.id,
        "provider": row.provider,
        "message_external_id": row.message_external_id,
        "sender": row.sender,
        "subject": row.subject,
        "suggestion_type": row.suggestion_type,
        "title": row.title,
        "description": row.description,
        "due_at": row.due_at.isoformat() if row.due_at else None,
        "priority": row.priority,
        "confidence": row.confidence,
        "reason": row.reason,
        "uncertainty": row.uncertainty,
        "status": row.status,
        "source_ref": row.source_ref,
        "created_task_id": row.created_task_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/suggestions")
def suggestions(status: str | None = Query(None), db: Session = Depends(get_db)):
    rows = list_suggestions(db, status=status)
    return [_to_dict(r) for r in rows]


@router.post("/suggestions/{suggestion_id}/accept")
def accept(suggestion_id: int, payload: dict | None = None, db: Session = Depends(get_db)):
    payload = payload or {}
    try:
        row = accept_suggestion(
            db,
            suggestion_id,
            title=payload.get("title"),
            description=payload.get("description"),
            due_at=_parse_dt(payload.get("due_at")),
            priority=payload.get("priority"),
        )
        return _to_dict(row)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/suggestions/{suggestion_id}/reject")
def reject(suggestion_id: int, db: Session = Depends(get_db)):
    try:
        row = reject_suggestion(db, suggestion_id)
        return _to_dict(row)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/messages/{provider}/{message_id}")
def inbox_message(provider: str, message_id: str, db: Session = Depends(get_db)):
    row = db.scalar(select(EmailMessageCache).where(EmailMessageCache.provider == provider, EmailMessageCache.external_id == message_id))
    if row is None:
        raise HTTPException(404, "Message not found in local cache. Fetch messages from the provider first.")
    return {
        "provider": row.provider,
        "external_id": row.external_id,
        "sender": row.sender,
        "subject": row.subject,
        "snippet": row.snippet,
        "body_text": row.body_text,
        "received_at": row.received_at.isoformat() if row.received_at else None,
        "is_unread": bool(row.is_unread),
        "raw": __import__("json").loads(row.raw_json) if row.raw_json else None,
    }
