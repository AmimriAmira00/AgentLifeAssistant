"""Deterministic email Q&A grounded strictly in retrieved provider messages.

No LLM, no invented facts, no sending.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.services import notification_service
from app.services.inbox_intelligence_service import ensure_suggestions_for_message


def _message_to_dict(msg) -> dict[str, Any]:
    from dataclasses import asdict

    d = dict(msg.__dict__) if hasattr(msg, "__dict__") else asdict(msg)
    if d.get("received_at"):
        d["received_at"] = d["received_at"].isoformat()
    return d


def answer_email_question(
    db: Session,
    *,
    provider: str,
    svc,
    question: str,
    query: str = "",
    unread_only: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    """Filter retrieved messages deterministically; never invent content or send mail."""
    limit = min(max(limit, 1), 25)
    messages = svc.list_messages(query=query or "", limit=limit, unread_only=bool(unread_only))
    items = [_message_to_dict(m) for m in messages]
    ai_enabled = notification_service.is_ai_email_processing_enabled(db)
    for item in items:
        if ai_enabled:
            try:
                ensure_suggestions_for_message(db, provider=provider, message=item)
            except Exception:
                pass

    q = (question or "").lower()
    matches = []
    for m in items:
        text = f"{m.get('subject','')} {m.get('snippet','')} {m.get('body_text','')}".lower()
        is_important = any(k in text for k in ["urgent", "important", "action required", "deadline", "asap", "final notice"])
        is_unanswered_hint = (
            "?" in (m.get("subject", "") + " " + (m.get("snippet") or ""))
            or any(k in text for k in ["please reply", "reply", "respond", "rsvp"])
        )
        if "important" in q and not is_important:
            continue
        if ("haven't answered" in q or "not answered" in q or "unanswered" in q) and not (
            m.get("is_unread") or is_unanswered_hint
        ):
            continue
        if "unread" in q and not m.get("is_unread"):
            continue
        keywords = [w for w in ["deadline", "assignment", "exam", "meeting", "appointment", "invoice", "payment", "professor", "manager"] if w in q]
        if keywords and not any(k in text for k in keywords):
            continue
        matches.append(m)

    filters = [
        "important", "unanswered", "haven't answered", "not answered", "unread",
        "deadline", "assignment", "exam", "meeting", "appointment", "invoice", "payment",
    ]
    selected = matches if any(x in q for x in filters) else items
    if not selected:
        answer = "No matching emails were found in the retrieved messages for that question."
    else:
        lines = [f"Found {len(selected)} matching email(s) from {provider} (based only on retrieved messages)."]
        for m in selected[:10]:
            lines.append(
                f"- {m.get('subject') or '(no subject)'} | from {m.get('sender') or 'unknown'} "
                f"| unread={bool(m.get('is_unread'))} | received={m.get('received_at') or 'unknown'} "
                f"| id={m.get('external_id')}"
            )
        answer = "\n".join(lines)
    return {
        "provider": provider,
        "question": question,
        "scope": {"query": query or "", "unread_only": bool(unread_only), "limit": limit},
        "answer": answer,
        "matches": selected[:10],
        "retrieved_count": len(items),
        "note": "Answer is based only on retrieved provider messages; no content was invented. No messages were sent.",
    }
