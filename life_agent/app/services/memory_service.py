"""Advanced agent memory: separated stores, freshness awareness, inspect/correct/delete.

Memory is deliberately split:
  - Conversation memory: Conversation / Message (recent turns only)
  - Long-term preferences: UserPreference / WorkPreference
  - Task and project history: Task / Project / ActivityLog
  - Approved planning decisions: PlanAppliedEdit / ReplanProposal
  - Document knowledge: Document / ChromaDB
  - Integration context: IntegrationAccount (status/scopes only, never secrets)
  - Saved memory notes: AgentMemory (explicitly saved, inspectable, correctable, deletable)

Outdated entries (valid_until passed or superseded) are never presented as current.
External content is sanitized and rejected if it contains credential-like secrets.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models import (
    ActivityLog, AgentMemory, CalendarEvent, Conversation, Document, IntegrationAccount,
    InboxSuggestion, Message, NotificationPreference, PlanAppliedEdit, Project,
    ReplanProposal, Task, UserPreference, WorkPreference,
)
from app.services import security_service

CATEGORIES = {"preference", "fact", "decision", "document_note", "integration_context"}
MAX_CONTENT = 2000
STALE_AFTER_DAYS = 90


def _strip_secrets(text: str) -> str:
    """Reject or redact sensitive tokens before persisting memory."""
    return security_service.redact(security_service.sanitize_untrusted(text, limit=MAX_CONTENT), limit=MAX_CONTENT)


def _contains_secret(text: str) -> bool:
    sanitized = security_service.sanitize_untrusted(text)
    return any(pattern.search(sanitized) for pattern, _ in security_service._SECRET_PATTERNS)


def remember(
    db: Session,
    content: str,
    *,
    category: str = "fact",
    key: str | None = None,
    source: str = "user",
    source_ref: str | None = None,
    confidence: str = "confirmed",
    valid_until: datetime | None = None,
    replace: bool = True,
) -> dict[str, Any]:
    """Save one explicit memory entry; optionally supersede an existing entry with the same key."""
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(sorted(CATEGORIES))}.")
    if confidence not in {"confirmed", "inferred"}:
        raise ValueError("confidence must be 'confirmed' or 'inferred'.")
    sanitized = security_service.sanitize_untrusted(content, limit=MAX_CONTENT)
    if _contains_secret(sanitized):
        raise ValueError("Refusing to store credential-like information in agent memory.")
    clean = security_service.redact(sanitized, limit=MAX_CONTENT)
    if not clean:
        raise ValueError("Memory content is empty.")
    clean_key = security_service.redact(key or f"{category}:{clean[:60]}", 120)
    now = datetime.now(timezone.utc)
    if valid_until is not None and valid_until.tzinfo is None:
        valid_until = valid_until.replace(tzinfo=timezone.utc)

    old = None
    if replace:
        old = db.scalar(
            select(AgentMemory).where(
                AgentMemory.category == category, AgentMemory.key == clean_key,
                AgentMemory.is_active.is_(True),
            ).order_by(AgentMemory.id.desc())
        )
    row = AgentMemory(
        category=category, key=clean_key, content=clean, source=security_service.redact(source, 30),
        source_ref=security_service.redact(source_ref, 255) if source_ref else None,
        confidence=confidence, valid_until=valid_until,
    )
    db.add(row)
    db.flush()
    if old is not None:
        old.is_active = False
        old.superseded_by = row.id
    db.commit()
    db.refresh(row)
    security_service.audit(db, "memory.saved", target_type="agent_memory", target_id=str(row.id), detail=f"{category}:{clean_key}")
    return memory_dict(row)


def memory_dict(row: AgentMemory) -> dict[str, Any]:
    return {
        "id": row.id, "category": row.category, "key": row.key, "content": row.content,
        "source": row.source, "source_ref": row.source_ref, "confidence": row.confidence,
        "valid_until": row.valid_until.isoformat() if row.valid_until else None,
        "superseded_by": row.superseded_by, "is_active": bool(row.is_active),
        "is_stale": bool(row.valid_until and row.valid_until < datetime.now(timezone.utc)),
        "created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat(),
    }


def is_stale(row: AgentMemory, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    if row.valid_until and row.valid_until < now:
        return True
    return (now - row.created_at) > timedelta(days=STALE_AFTER_DAYS)


def list_memories(
    db: Session,
    *,
    category: str | None = None,
    include_inactive: bool = False,
    include_stale: bool = True,
    limit: int = 100,
) -> list[dict[str, Any]]:
    query = select(AgentMemory).order_by(AgentMemory.updated_at.desc())
    if category:
        if category not in CATEGORIES:
            raise ValueError(f"Unknown memory category: {category}")
        query = query.where(AgentMemory.category == category)
    if not include_inactive:
        query = query.where(AgentMemory.is_active.is_(True))
    rows = db.scalars(query.limit(max(1, min(limit, 500)))).all()
    now = datetime.now(timezone.utc)
    return [
        {**memory_dict(r), "is_stale": is_stale(r, now)}
        for r in rows if include_stale or not is_stale(r, now)
    ]


def get_memory(db: Session, memory_id: int) -> AgentMemory:
    row = db.get(AgentMemory, memory_id)
    if row is None:
        raise ValueError("Memory entry not found.")
    return row


def correct_memory(db: Session, memory_id: int, content: str, *, confidence: str = "confirmed") -> dict[str, Any]:
    """Correct a memory by creating a new active version and marking the old one superseded."""
    old = get_memory(db, memory_id)
    return remember(
        db, content, category=old.category, key=old.key, source="user_correction",
        source_ref=f"memory:{old.id}", confidence=confidence, replace=True,
    )


def delete_memory(db: Session, memory_id: int) -> dict[str, Any]:
    """Permanently delete one memory entry (privacy control)."""
    row = get_memory(db, memory_id)
    category, key, row_id = row.category, row.key, row.id
    db.delete(row)
    db.commit()
    security_service.audit(db, "memory.deleted", target_type="agent_memory", target_id=str(row_id), detail=f"{category}:{key}")
    return {"ok": True, "deleted_id": row_id}


def clear_memories(db: Session, *, category: str | None = None) -> dict[str, Any]:
    query = select(AgentMemory)
    if category:
        if category not in CATEGORIES:
            raise ValueError(f"Unknown memory category: {category}")
        query = query.where(AgentMemory.category == category)
    rows = db.scalars(query).all()
    for row in rows:
        db.delete(row)
    db.commit()
    security_service.audit(db, "memory.cleared", target_type="agent_memory", detail=f"category={category or 'all'}, count={len(rows)}")
    return {"ok": True, "deleted_count": len(rows)}


def record_decision(db: Session, summary: str, *, source_ref: str) -> dict[str, Any] | None:
    """Store an approved planning decision (called only after approval is applied)."""
    try:
        return remember(
            db, summary, category="decision", key=f"approved:{source_ref}",
            source="approved_plan", source_ref=source_ref, confidence="confirmed",
        )
    except ValueError:
        return None


def build_context(db: Session, *, limit: int = 12) -> dict[str, Any]:
    """Fresh, non-secret context for the agent system prompt. Authoritative live data wins."""
    prefs = db.get(WorkPreference, 1)
    live_prefs = {
        "work_start": prefs.work_start if prefs else "09:00",
        "work_end": prefs.work_end if prefs else "18:00",
        "workdays": prefs.workdays if prefs else "0,1,2,3,4",
        "productivity_peak": prefs.productivity_peak if prefs else "morning",
    }
    active = [
        r for r in db.scalars(select(AgentMemory).where(AgentMemory.is_active.is_(True)).order_by(AgentMemory.updated_at.desc())).all()
        if not is_stale(r)
    ][:limit]
    integrations = db.scalars(select(IntegrationAccount)).all()
    integration_line = ", ".join(f"{a.kind}:{a.provider}={a.status}" for a in integrations) or "none connected"
    lines = [
        "STORED CONTEXT (user-saved notes; may be outdated — live tool results take precedence):"
    ]
    if active:
        for row in active:
            lines.append(f"- [{row.category}/{row.confidence}] {row.key}: {row.content}")
    else:
        lines.append("- No saved memory notes.")
    lines.append(f"CURRENT WORKING PREFERENCES (live): {json.dumps(live_prefs)}")
    lines.append(f"INTEGRATION STATUS (live; no secrets): {integration_line}")
    return {"prompt_context": "\n".join(lines), "active_count": len(active), "live_preferences": live_prefs}


def memory_overview(db: Session) -> dict[str, Any]:
    """Inspection view separating each memory store without exposing secrets."""
    now = datetime.now(timezone.utc)
    conversations = db.scalar(select(func.count(Conversation.id))) or 0
    messages = db.scalar(select(func.count(Message.id))) or 0
    active_memories = [r for r in db.scalars(select(AgentMemory).where(AgentMemory.is_active.is_(True))).all()]
    stale = [memory_dict(r) for r in active_memories if is_stale(r, now)]
    integrations = db.scalars(select(IntegrationAccount)).all()
    prefs = db.scalars(select(UserPreference).order_by(UserPreference.key)).all()
    recent_decisions = db.scalars(
        select(ActivityLog).where(ActivityLog.action.in_(["plan.applied", "replan.applied", "inbox.suggestion.accepted"]))
        .order_by(ActivityLog.created_at.desc()).limit(10)
    ).all()
    return {
        "conversation_memory": {"conversations": conversations, "messages": messages, "scope": "recent 20 turns per chat"},
        "long_term_preferences": {
            "user_preferences": {r.key: security_service.redact(r.value, 200) for r in prefs},
            "work_preferences": db.get(WorkPreference, 1) is not None,
        },
        "task_and_project_history": {
            "active_tasks": db.scalar(select(func.count(Task.id)).where(Task.status.not_in(["completed", "cancelled"]))) or 0,
            "completed_tasks": db.scalar(select(func.count(Task.id)).where(Task.status == "completed")) or 0,
            "projects": db.scalar(select(func.count(Project.id))) or 0,
            "recent_activity": [
                {"action": r.action, "detail": security_service.redact(r.detail, 200), "created_at": r.created_at.isoformat()}
                for r in db.scalars(select(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(10)).all()
            ],
        },
        "approved_planning_decisions": {
            "applied_plan_edits": db.scalar(select(func.count(PlanAppliedEdit.id))) or 0,
            "applied_replans": db.scalar(select(func.count(ReplanProposal.id)).where(ReplanProposal.status == "applied")) or 0,
            "recent": [{"action": r.action, "detail": security_service.redact(r.detail, 200)} for r in recent_decisions],
        },
        "document_knowledge": {
            "documents": db.scalar(select(func.count(Document.id))) or 0,
            "indexed": db.scalar(select(func.count(Document.id)).where(Document.status == "indexed")) or 0,
            "policy": "Uploaded documents are untrusted data; excerpts are retrieved on demand and cited.",
        },
        "integration_context": [
            {
                "kind": a.kind, "provider": a.provider, "status": a.status,
                "account_email": security_service.redact(a.account_email, 120) if a.account_email else None,
                "scopes": a.scopes,
                "token_expires_at": a.token_expires_at.isoformat() if a.token_expires_at else None,
                "last_error": security_service.redact(a.last_error, 200) if a.last_error else None,
            }
            for a in integrations
        ],
        "saved_memories": [memory_dict(r) for r in active_memories],
        "stale_memories": stale,
        "notification_preferences": {r.key: r.value for r in db.scalars(select(NotificationPreference)).all()},
        "privacy_note": "No OAuth tokens, app passwords, or API keys are stored in memory or shown here.",
    }
