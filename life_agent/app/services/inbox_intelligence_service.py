from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import EmailMessageCache, InboxSuggestion, Task, utcnow
from app.services import task_service


ACTION_KEYWORDS = [
    "assignment", "submit", "deadline", "due", "exam", "meeting", "appointment",
    "respond", "reply", "please review", "action required", "reminder", "schedule",
]
URGENT_KEYWORDS = ["urgent", "asap", "important", "immediately", "final notice"]
DATE_PATTERNS = [
    r"\b(?:due|deadline|by|before|on)\s+([A-Za-z]{3,9}\s+\d{1,2}(?:,\s*\d{4})?)",
    r"\b(?:due|deadline|by|before|on)\s+(\d{4}-\d{2}-\d{2})",
]


def _parse_date_hint(text: str) -> datetime | None:
    for pat in DATE_PATTERNS:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if not m:
            continue
        raw = m.group(1).strip()
        for fmt in ("%B %d, %Y", "%b %d, %Y", "%B %d", "%b %d", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw, fmt)
                if "%Y" not in fmt:
                    dt = dt.replace(year=datetime.now().year)
                return dt.replace(tzinfo=timezone.utc)
            except Exception:
                continue
    return None


def _priority(text: str, due_at: datetime | None) -> str:
    lowered = text.lower()
    if any(k in lowered for k in URGENT_KEYWORDS):
        return "urgent"
    if due_at:
        days = (due_at.date() - datetime.now(timezone.utc).date()).days
        if days <= 1:
            return "high"
        if days <= 3:
            return "medium"
    if "exam" in lowered or "assignment" in lowered:
        return "high"
    return "medium"


def _confidence(text: str, due_at: datetime | None) -> str:
    score = 0
    lowered = text.lower()
    if any(k in lowered for k in ACTION_KEYWORDS):
        score += 1
    if due_at:
        score += 1
    if "?" in text or "please" in lowered:
        score += 1
    if score >= 3:
        return "high"
    if score == 2:
        return "medium"
    return "low"


def extract_suggestions(message: dict) -> list[dict]:
    subject = (message.get("subject") or "").strip()
    body = (message.get("body_text") or message.get("snippet") or "").strip()
    sender = (message.get("sender") or "").strip()
    text = f"{subject}\n{body}".strip()
    lowered = text.lower()
    if not any(k in lowered for k in ACTION_KEYWORDS):
        return []

    due_at = _parse_date_hint(text)
    title = subject or "Follow up on important email"
    if "assignment" in lowered and "assignment" not in title.lower():
        title = f"Assignment: {title}"
    elif "exam" in lowered and "exam" not in title.lower():
        title = f"Exam: {title}"
    elif ("reply" in lowered or "respond" in lowered) and "reply" not in title.lower():
        title = f"Reply: {title}"

    reason_bits = []
    for k in ACTION_KEYWORDS:
        if k in lowered:
            reason_bits.append(k)
    reason = "Detected actionable cues: " + ", ".join(sorted(set(reason_bits))[:5])
    if due_at:
        reason += f". Date mention interpreted as deadline {due_at.date().isoformat()} (date-parse interpretation; verify)."
    uncertainty = "Interpretation of source email, not a confirmed task."
    if due_at:
        uncertainty += f" Deadline {due_at.date().isoformat()} was inferred from wording in the message; confirm with the sender."
    else:
        uncertainty += " No explicit deadline was found; review the original message before accepting."
    if title != subject:
        uncertainty += " The suggested title was derived from keywords rather than copied verbatim."

    suggestion = {
        "suggestion_type": "task",
        "title": title[:240],
        "description": (body[:1000] or subject or "Review the source email.").strip(),
        "due_at": due_at,
        "priority": _priority(text, due_at),
        "confidence": _confidence(text, due_at),
        "reason": reason,
        "uncertainty": uncertainty,
    }
    return [suggestion]


def _parse_dt(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def upsert_message_cache(db: Session, *, provider: str, message: dict) -> EmailMessageCache:
    row = db.scalar(select(EmailMessageCache).where(EmailMessageCache.provider == provider, EmailMessageCache.external_id == message["external_id"]))
    if row is None:
        row = EmailMessageCache(provider=provider, external_id=message["external_id"])
        db.add(row)
    row.sender = message.get("sender")
    row.subject = message.get("subject")
    row.snippet = message.get("snippet")
    row.body_text = message.get("body_text")
    row.received_at = _parse_dt(message.get("received_at"))
    row.is_unread = bool(message.get("is_unread"))
    row.raw_json = json.dumps(message.get("raw") or {}, ensure_ascii=False)
    db.commit(); db.refresh(row)
    return row


def ensure_suggestions_for_message(db: Session, *, provider: str, message: dict) -> list[InboxSuggestion]:
    upsert_message_cache(db, provider=provider, message=message)
    existing = db.scalars(select(InboxSuggestion).where(InboxSuggestion.provider == provider, InboxSuggestion.message_external_id == message["external_id"])).all()
    if existing:
        return list(existing)
    created = []
    for s in extract_suggestions(message):
        row = InboxSuggestion(
            provider=provider,
            message_external_id=message["external_id"],
            sender=message.get("sender"),
            subject=message.get("subject"),
            suggestion_type=s["suggestion_type"],
            title=s["title"],
            description=s["description"],
            due_at=s["due_at"],
            priority=s["priority"],
            confidence=s["confidence"],
            reason=s["reason"],
            uncertainty=s.get("uncertainty"),
            status="pending",
            source_ref=f"{provider}:{message['external_id']}",
        )
        db.add(row)
        created.append(row)
    db.commit()
    for row in created:
        db.refresh(row)
    return created


def list_suggestions(db: Session, status: str | None = None) -> list[InboxSuggestion]:
    q = select(InboxSuggestion).order_by(InboxSuggestion.created_at.desc())
    if status:
        q = q.where(InboxSuggestion.status == status)
    return list(db.scalars(q).all())


def accept_suggestion(db: Session, suggestion_id: int, *, title: str | None = None, description: str | None = None, due_at=None, priority: str | None = None) -> InboxSuggestion:
    row = db.get(InboxSuggestion, suggestion_id)
    if row is None:
        raise ValueError("Suggestion not found.")
    if row.status == "accepted" and row.created_task_id:
        return row
    # duplicate prevention by source_ref
    if row.source_ref:
        existing_task = db.scalar(select(Task).where(Task.source_ref == row.source_ref))
        if existing_task:
            row.status = "accepted"; row.created_task_id = existing_task.id; db.commit(); db.refresh(row); return row
    task = task_service.create_task(
        db,
        title=title or row.title,
        description=description or row.description,
        priority=priority or row.priority,
        due_at=due_at if due_at is not None else row.due_at,
        category="email",
    )
    # mark source
    task.source_kind = "email"
    task.source_ref = row.source_ref
    row.status = "accepted"
    row.created_task_id = task.id
    db.commit(); db.refresh(row)
    return row


def reject_suggestion(db: Session, suggestion_id: int) -> InboxSuggestion:
    row = db.get(InboxSuggestion, suggestion_id)
    if row is None:
        raise ValueError("Suggestion not found.")
    row.status = "rejected"
    db.commit(); db.refresh(row)
    return row
