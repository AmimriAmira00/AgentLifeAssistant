"""Notification preferences, deterministic checks, and email delivery history."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import ActivityLog, CalendarEvent, NotificationDelivery, NotificationPreference, Task, utcnow
from app.services import habit_service
from app.services.integrations.email_delivery import is_configured as smtp_is_configured, send_email

DEFAULTS = {
    "notifications_enabled": "false",
    "notification_channel": "email",  # email only for now
    "notification_email_to": "",
    "upcoming_deadline_enabled": "true",
    "upcoming_deadline_minutes": "60",
    "overdue_enabled": "true",
    "daily_agenda_enabled": "true",
    "daily_agenda_hour": "8",
    "weekly_summary_enabled": "true",
    "weekly_summary_weekday": "0",  # Monday
    "weekly_summary_hour": "8",
    "schedule_change_enabled": "true",
    "habit_reminders_enabled": "false",
    # Proactive assistance (opt-in; minimal = important deadlines only)
    "proactive_notifications_enabled": "false",
    "proactive_mode": "minimal",
    # Privacy / permission opt-outs (default OFF: no AI email processing, no sending)
    "ai_email_processing_enabled": "false",
    "email_send_enabled": "false",
}


def _get(db: Session, key: str) -> str:
    row = db.scalar(select(NotificationPreference).where(NotificationPreference.key == key))
    if row is None:
        return DEFAULTS.get(key, "")
    return row.value


def get_preferences(db: Session) -> dict[str, Any]:
    prefs = {k: _get(db, k) for k in DEFAULTS}
    # typed view
    def b(v): return str(v).lower() in {"1","true","yes","on"}
    def i(v, d):
        try: return int(v)
        except Exception: return d
    return {
        **prefs,
        "notifications_enabled_bool": b(prefs["notifications_enabled"]),
        "smtp_configured": smtp_is_configured(),
    }


def set_preference(db: Session, key: str, value: str) -> dict[str, Any]:
    if key not in DEFAULTS:
        raise ValueError("Unknown notification preference.")
    row = db.scalar(select(NotificationPreference).where(NotificationPreference.key == key))
    if row is None:
        row = NotificationPreference(key=key, value=str(value))
        db.add(row)
    else:
        row.value = str(value)
        row.updated_at = utcnow()
    db.commit()
    return get_preferences(db)


def is_ai_email_processing_enabled(db: Session) -> bool:
    return _enabled(db, "ai_email_processing_enabled")


def is_email_send_enabled(db: Session) -> bool:
    return _enabled(db, "email_send_enabled")


def _recipient(db: Session) -> str:
    to = (_get(db, "notification_email_to") or "").strip()
    if to:
        return to
    from app.config import settings
    return (settings.notification_email_to or "").strip()


def _enabled(db: Session, key: str = "notifications_enabled") -> bool:
    return str(_get(db, key)).lower() in {"1","true","yes","on"}


def _log(db: Session, action: str, detail: str, entity_id: str | None = None) -> None:
    db.add(ActivityLog(action=action, entity_type="notification", entity_id=entity_id, detail=detail[:500]))


def enqueue(db: Session, *, kind: str, subject: str, body: str, recipient: str | None = None, dedupe_key: str | None = None, scheduled_for: datetime | None = None) -> NotificationDelivery | None:
    to = (recipient or _recipient(db)).strip()
    if not to:
        return None
    if dedupe_key:
        existing = db.scalar(select(NotificationDelivery).where(NotificationDelivery.dedupe_key == dedupe_key))
        if existing:
            return existing
    row = NotificationDelivery(
        kind=kind,
        channel="email",
        recipient=to,
        subject=subject[:240],
        body=body,
        status="pending",
        attempts=0,
        dedupe_key=dedupe_key,
        scheduled_for=scheduled_for,
    )
    db.add(row)
    _log(db, "notification.enqueued", f"{kind}: {subject}", dedupe_key)
    db.commit()
    db.refresh(row)
    return row


def _enqueue_once(db: Session, *, kind: str, subject: str, body: str, recipient: str, dedupe_key: str | None = None, scheduled_for: datetime | None = None) -> bool:
    """Enqueue only if no delivery with this dedupe_key exists; returns True when newly created."""
    if dedupe_key and db.scalar(select(NotificationDelivery.id).where(NotificationDelivery.dedupe_key == dedupe_key)):
        return False
    return enqueue(db, kind=kind, subject=subject, body=body, recipient=recipient, dedupe_key=dedupe_key, scheduled_for=scheduled_for) is not None


def send_pending(db: Session, limit: int = 20) -> dict:
    rows = db.scalars(
        select(NotificationDelivery)
        .where(NotificationDelivery.status.in_(["pending", "retrying"]))
        .order_by(NotificationDelivery.created_at)
        .limit(limit)
    ).all()
    sent = 0
    failed = 0
    for row in rows:
        if row.scheduled_for and row.scheduled_for > utcnow():
            continue
        if row.attempts >= 3:
            row.status = "failed"
            row.last_error = row.last_error or "Max retry attempts reached"
            db.commit()
            continue
        try:
            send_email(to=row.recipient, subject=row.subject, body=row.body)
            row.status = "sent"
            row.sent_at = utcnow()
            row.attempts += 1
            row.last_error = None
            _log(db, "notification.sent", f"{row.kind}: {row.subject}", row.dedupe_key)
            db.commit()
            sent += 1
        except Exception as exc:
            row.attempts += 1
            row.last_error = str(exc)[:500]
            row.status = "retrying" if row.attempts < 3 else "failed"
            _log(db, "notification.failed", f"{row.kind}: {row.last_error}", row.dedupe_key)
            db.commit()
            failed += 1
    return {"sent": sent, "failed": failed, "checked": len(rows)}


def list_history(db: Session, limit: int = 100) -> list[dict[str, Any]]:
    rows = db.scalars(select(NotificationDelivery).order_by(NotificationDelivery.created_at.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "kind": r.kind,
            "channel": r.channel,
            "recipient": r.recipient,
            "subject": r.subject,
            "body": r.body,
            "status": r.status,
            "attempts": r.attempts,
            "last_error": r.last_error,
            "dedupe_key": r.dedupe_key,
            "scheduled_for": r.scheduled_for.isoformat() if r.scheduled_for else None,
            "sent_at": r.sent_at.isoformat() if r.sent_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


def send_test_notification(db: Session) -> dict:
    to = _recipient(db)
    if not to:
        raise ValueError("No notification recipient configured.")
    row = enqueue(db, kind="test", subject="Life Agent test notification", body="This is a test notification from Life Agent.", recipient=to, dedupe_key=None)
    if row is None:
        raise ValueError("No notification recipient configured.")
    result = send_pending(db, limit=10)
    db.refresh(row)
    return {"ok": row.status == "sent", "delivery": row.status, "result": result, "id": row.id}


def check_and_enqueue(db: Session, now: datetime | None = None) -> dict:
    """Deterministic checks. No LLM."""
    now = now or datetime.now(timezone.utc)
    if not _enabled(db, "notifications_enabled"):
        return {"enabled": False, "enqueued": 0}

    enqueued = 0
    recipient = _recipient(db)
    if not recipient:
        return {"enabled": True, "enqueued": 0, "warning": "No recipient configured"}

    # Upcoming deadlines
    if _enabled(db, "upcoming_deadline_enabled"):
        minutes = int(_get(db, "upcoming_deadline_minutes") or "60")
        window_end = now + timedelta(minutes=minutes)
        tasks = db.scalars(select(Task).where(Task.status.not_in(["completed", "cancelled"]), Task.due_at.is_not(None))).all()
        for t in tasks:
            due = t.due_at
            if due is None:
                continue
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if now <= due <= window_end:
                key = f"upcoming:{t.id}:{due.date().isoformat()}:{minutes}"
                body = f"Task '{t.title}' is due at {due.isoformat()}. Priority: {t.priority}. Status: {t.status}."
                if _enqueue_once(db, kind="upcoming_deadline", subject=f"Upcoming deadline: {t.title}", body=body, recipient=recipient, dedupe_key=key):
                    enqueued += 1

    # Overdue
    if _enabled(db, "overdue_enabled"):
        tasks = db.scalars(select(Task).where(Task.status.not_in(["completed", "cancelled"]), Task.due_at.is_not(None))).all()
        for t in tasks:
            due = t.due_at
            if due is None:
                continue
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            if due < now:
                key = f"overdue:{t.id}:{now.date().isoformat()}"
                body = f"Task '{t.title}' is overdue (due {due.isoformat()}). Priority: {t.priority}. Status: {t.status}."
                if _enqueue_once(db, kind="overdue", subject=f"Overdue task: {t.title}", body=body, recipient=recipient, dedupe_key=key):
                    enqueued += 1

    # Daily agenda (once per day after configured hour)
    if _enabled(db, "daily_agenda_enabled"):
        hour = int(_get(db, "daily_agenda_hour") or "8")
        if now.hour >= hour:
            key = f"agenda:{now.date().isoformat()}"
            # build deterministic agenda summary
            start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
            end = start + timedelta(days=1)
            todays_tasks = db.scalars(select(Task).where(Task.status.not_in(["completed","cancelled"]))).all()
            due_today = []
            for t in todays_tasks:
                if t.due_at:
                    d = t.due_at if t.due_at.tzinfo else t.due_at.replace(tzinfo=timezone.utc)
                    if start <= d < end:
                        due_today.append(t)
            events = db.scalars(select(CalendarEvent).where(CalendarEvent.start_at < end, CalendarEvent.end_at > start).order_by(CalendarEvent.start_at)).all()
            lines = [f"Daily agenda for {now.date().isoformat()}"]
            lines.append("Tasks due today:" if due_today else "Tasks due today: none")
            for t in due_today[:20]:
                lines.append(f"- {t.title} [{t.priority}] due {t.due_at.isoformat() if t.due_at else ''}")
            lines.append("Calendar events today:" if events else "Calendar events today: none")
            for e in events[:20]:
                lines.append(f"- {e.title} {e.start_at.isoformat()} - {e.end_at.isoformat()} ({e.source_provider or e.source})")
            if _enqueue_once(db, kind="daily_agenda", subject=f"Daily agenda - {now.date().isoformat()}", body="\n".join(lines), recipient=recipient, dedupe_key=key):
                enqueued += 1

    # Weekly summary
    if _enabled(db, "weekly_summary_enabled"):
        weekday = int(_get(db, "weekly_summary_weekday") or "0")
        hour = int(_get(db, "weekly_summary_hour") or "8")
        if now.weekday() == weekday and now.hour >= hour:
            # ISO week key
            iso = now.isocalendar()
            key = f"weekly:{iso.year}-W{iso.week:02d}"
            start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
            end = start + timedelta(days=7)
            tasks = db.scalars(select(Task)).all()
            completed = [t for t in tasks if t.status == "completed" and t.completed_at and (t.completed_at if t.completed_at.tzinfo else t.completed_at.replace(tzinfo=timezone.utc)) >= start]
            overdue = [t for t in tasks if t.status not in {"completed","cancelled"} and t.due_at and (t.due_at if t.due_at.tzinfo else t.due_at.replace(tzinfo=timezone.utc)) < now]
            pending = [t for t in tasks if t.status not in {"completed","cancelled"}]
            lines = [f"Weekly summary ({iso.year}-W{iso.week:02d})", f"Completed this week: {len(completed)}", f"Pending: {len(pending)}", f"Overdue: {len(overdue)}"]
            for t in overdue[:15]:
                lines.append(f"- Overdue: {t.title} (due {t.due_at.isoformat() if t.due_at else 'n/a'})")
            if _enqueue_once(db, kind="weekly_summary", subject=f"Weekly summary - {iso.year}-W{iso.week:02d}", body="\n".join(lines), recipient=recipient, dedupe_key=key):
                enqueued += 1

    # Habit reminders (deterministic; only for habits explicitly marked reminder_enabled)
    if _enabled(db, "habit_reminders_enabled"):
        local_now = now.astimezone(habit_service._zone()) if now.tzinfo else now.replace(tzinfo=habit_service._zone())
        today = local_now.date()
        for occ in habit_service.occurrences_for_range(db, today, 1):
            if not occ["reminder_enabled"] or occ["completed"] or not occ["time_of_day"]:
                continue
            hh, mm = occ["time_of_day"].split(":")
            remind_at = datetime.combine(today, habit_service.time(int(hh), int(mm)), tzinfo=habit_service._zone())
            if remind_at <= local_now < remind_at + timedelta(minutes=30):
                key = f"habit_reminder:{occ['habit_id']}:{today.isoformat()}"
                body = f"Reminder: '{occ['title']}' ({occ['schedule_type']}) is scheduled for {occ['time_of_day']} today."
                if _enqueue_once(db, kind="habit_reminder", subject=f"Habit reminder: {occ['title']}", body=body, recipient=recipient, dedupe_key=key):
                    enqueued += 1

    return {"enabled": True, "enqueued": enqueued}


def notify_schedule_change(db: Session, *, title: str, change: str, when: str | None = None) -> None:
    if not _enabled(db, "notifications_enabled") or not _enabled(db, "schedule_change_enabled"):
        return
    recipient = _recipient(db)
    if not recipient:
        return
    now = datetime.now(timezone.utc)
    key = f"schedule_change:{change}:{title}:{when or now.date().isoformat()}"
    body = f"Schedule change detected: {change}\nEvent: {title}\nWhen: {when or 'n/a'}\nTime: {now.isoformat()}"
    enqueue(db, kind="schedule_change", subject=f"Schedule change: {title}", body=body, recipient=recipient, dedupe_key=key)
