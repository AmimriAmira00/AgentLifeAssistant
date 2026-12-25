import json
from datetime import datetime, timezone
from langchain_core.tools import tool
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.database.models import CalendarEvent, PendingAction, Task, UserPreference
from app.services import task_service, calendar_service, planning_service, notification_service
from app.services.inbox_intelligence_service import list_suggestions, ensure_suggestions_for_message
from app.services import email_qa_service
from app.services.integrations.factory import get_email_provider
from app.agent.tools.documents import build_document_tools
from app.agent.tools.productivity import build_productivity_tools


def _parse_datetime(value: str | None) -> datetime | None:
    if value is None or not str(value).strip():
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Include a timezone offset (ISO-8601 with timezone).")
    return parsed.astimezone(timezone.utc)


def _parse_optional_int(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("Expected a whole number.")
    return value


def build_tools(db: Session):
    @tool
    def add_task(
        title: str,
        description: str = "",
        priority: str = "medium",
        due_at: str = "",
        start_at: str = "",
        estimated_minutes: int | None = None,
        category: str = "",
        energy_level: str = "medium",
        recurrence: str = "",
        depends_on_task_id: int | None = None,
    ) -> str:
        """Create a task. due_at/start_at must be ISO-8601 datetimes with timezone. Omit unknown values instead of guessing."""
        try:
            row = task_service.create_task(
                db,
                title=title,
                description=description or None,
                priority=priority.lower(),
                due_at=_parse_datetime(due_at),
                start_at=_parse_datetime(start_at),
                estimated_minutes=_parse_optional_int(estimated_minutes),
                category=category or None,
                energy_level=(energy_level or "medium").lower(),
                recurrence=recurrence or None,
                depends_on_task_id=depends_on_task_id,
            )
            return json.dumps({"ok": True, "task": {
                "id": row.id, "title": row.title, "priority": row.priority, "status": row.status,
                "due_at": row.due_at.isoformat() if row.due_at else None,
                "start_at": row.start_at.isoformat() if row.start_at else None,
                "estimated_minutes": row.estimated_minutes,
                "category": row.category,
                "energy_level": row.energy_level,
                "recurrence": row.recurrence,
                "depends_on_task_id": row.depends_on_task_id,
            }})
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def list_tasks(status: str = "") -> str:
        """List tasks. status can be pending, in_progress, completed, cancelled, blocked, or empty for non-completed."""
        rows = task_service.get_tasks(db, status=status or None, include_completed=not status)
        now = datetime.now(timezone.utc)
        return json.dumps({
            "ok": True,
            "count": len(rows),
            "tasks": [{
                "id": t.id, "title": t.title, "priority": t.priority, "status": t.status,
                "due_at": t.due_at.isoformat() if t.due_at else None,
                "start_at": t.start_at.isoformat() if t.start_at else None,
                "estimated_minutes": t.estimated_minutes,
                "actual_minutes": t.actual_minutes,
                "category": t.category,
                "progress": t.progress,
                "energy_level": t.energy_level,
                "depends_on_task_id": t.depends_on_task_id,
                "recurrence": t.recurrence,
                "overdue": bool(t.due_at and t.due_at < now and t.status not in {"completed", "cancelled"}),
            } for t in rows],
        }, ensure_ascii=False)

    @tool
    def update_task(task_id: int, title: str = "", description: str = "", priority: str = "", status: str = "", due_at: str = "", start_at: str = "", estimated_minutes: int | None = None, actual_minutes: int | None = None, category: str = "", progress: int | None = None, recurrence: str = "", depends_on_task_id: int | None = None, energy_level: str = "") -> str:
        """Update a task. Only provided fields change. Datetimes must include timezone."""
        changes = {}
        if title: changes["title"] = title
        if description: changes["description"] = description
        if priority: changes["priority"] = priority.lower()
        if status: changes["status"] = status.lower()
        if due_at: changes["due_at"] = _parse_datetime(due_at)
        if start_at: changes["start_at"] = _parse_datetime(start_at)
        if estimated_minutes is not None: changes["estimated_minutes"] = estimated_minutes
        if actual_minutes is not None: changes["actual_minutes"] = actual_minutes
        if category: changes["category"] = category
        if progress is not None: changes["progress"] = progress
        if recurrence: changes["recurrence"] = recurrence
        if depends_on_task_id is not None: changes["depends_on_task_id"] = depends_on_task_id
        if energy_level: changes["energy_level"] = energy_level.lower()
        try:
            row = task_service.update_task(db, task_id, **changes)
            return json.dumps({"ok": True, "task": {"id": row.id, "title": row.title, "status": row.status, "priority": row.priority, "progress": row.progress}})
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def complete_task(task_id: int) -> str:
        """Mark a task completed."""
        try:
            row = task_service.complete_task(db, task_id)
            return json.dumps({"ok": True, "task": {"id": row.id, "title": row.title, "status": row.status, "completed_at": row.completed_at.isoformat() if row.completed_at else None}})
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool("delete_task")
    def request_delete_task(task_id: int) -> str:
        """Request task deletion; the user must confirm in the app before deletion happens."""
        row = db.get(Task, task_id)
        if row is None:
            return json.dumps({"ok": False, "error": "Task not found."})
        action = PendingAction(action="delete_task", payload=json.dumps({"task_id": task_id, "title": row.title}))
        db.add(action); db.commit(); db.refresh(action)
        return json.dumps({"ok": True, "confirmation_required": True, "pending_action_id": action.id, "message": f"Confirmation required before deleting task '{row.title}'."})

    @tool
    def get_overdue_tasks() -> str:
        """List overdue tasks."""
        rows = task_service.get_overdue_tasks(db)
        return json.dumps({"ok": True, "count": len(rows), "tasks": [{"id": t.id, "title": t.title, "due_at": t.due_at.isoformat() if t.due_at else None, "priority": t.priority, "status": t.status} for t in rows]})

    @tool
    def create_event(title: str, start_at: str, end_at: str, description: str = "", location: str = "", is_flexible: bool = True) -> str:
        """Create a local calendar event. start_at/end_at are ISO-8601 with timezone. Ask for missing times; do not guess."""
        try:
            row = calendar_service.create_event(db, title, _parse_datetime(start_at), _parse_datetime(end_at), description or None, location or None, is_flexible=is_flexible)
            return json.dumps({"ok": True, "event": {"id": row.id, "title": row.title, "start_at": row.start_at.isoformat(), "end_at": row.end_at.isoformat(), "is_flexible": row.is_flexible}})
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def list_events(start: str = "", end: str = "") -> str:
        """List calendar events in a time range. start/end are ISO-8601 datetimes with timezone."""
        rows = calendar_service.get_events(db, _parse_datetime(start), _parse_datetime(end))
        return json.dumps({"ok": True, "count": len(rows), "events": [{"id": e.id, "title": e.title, "start_at": e.start_at.isoformat(), "end_at": e.end_at.isoformat(), "location": e.location, "source": e.source, "is_flexible": e.is_flexible} for e in rows]})

    @tool
    def check_event_conflicts(start_at: str, end_at: str, exclude_event_id: int | None = None) -> str:
        """Deterministically check whether a proposed time conflicts with existing events."""
        try:
            conflicts = calendar_service.find_conflicts(db, _parse_datetime(start_at), _parse_datetime(end_at), exclude_id=exclude_event_id)
            return json.dumps({"ok": True, "conflict_count": len(conflicts), "conflicts": conflicts})
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def propose_daily_plan(day: str = "") -> str:
        """Propose a day plan. Does not save or move anything."""
        from datetime import date
        target = date.fromisoformat(day) if day else None
        return json.dumps({"ok": True, "proposal": planning_service.daily_plan(db, target)}, ensure_ascii=False)

    @tool
    def get_preferences() -> str:
        """Read saved user preferences."""
        rows = db.scalars(select(UserPreference).order_by(UserPreference.key)).all()
        return json.dumps({"ok": True, "preferences": {r.key: r.value for r in rows}})

    @tool
    def save_preference(key: str, value: str) -> str:
        """Save an explicit user preference."""
        if key not in {"preferred_language", "working_hours", "daily_routine", "reminder_preferences"}:
            return json.dumps({"ok": False, "error": "Unsupported preference key."})
        row = db.scalar(select(UserPreference).where(UserPreference.key == key))
        if row:
            row.value = value.strip()
        else:
            db.add(UserPreference(key=key, value=value.strip()))
        from app.services import work_preferences_service
        work_preferences_service.apply_legacy_preference(db, key, value.strip())
        db.commit()
        return json.dumps({"ok": True, "key": key, "value": value.strip()})

    @tool
    def list_inbox_suggestions(status: str = "pending") -> str:
        """List email-derived task suggestions (pending/accepted/rejected). Suggestions are never auto-created as tasks."""
        rows = list_suggestions(db, status=status or None)
        return json.dumps({"ok": True, "count": len(rows), "suggestions": [{
            "id": r.id, "provider": r.provider, "message_external_id": r.message_external_id,
            "sender": r.sender, "subject": r.subject, "title": r.title,
            "due_at": r.due_at.isoformat() if r.due_at else None, "priority": r.priority,
            "confidence": r.confidence, "reason": r.reason, "uncertainty": r.uncertainty, "status": r.status,
        } for r in rows]}, ensure_ascii=False)

    @tool
    def email_question(provider: str, question: str, query: str = "", unread_only: bool = False, limit: int = 10) -> str:
        """Answer an email question using retrieved provider messages only. No invented content. No email sending. provider=gmail|outlook|yahoo."""
        try:
            svc = get_email_provider(provider, db)
            result = email_qa_service.answer_email_question(
                db,
                provider=provider,
                svc=svc,
                question=question,
                query=query,
                unread_only=unread_only,
                limit=limit,
            )
            return json.dumps({"ok": True, **result}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    from app.agent.tools.memory import build_memory_tools
    return [add_task, list_tasks, update_task, complete_task, request_delete_task, get_overdue_tasks, create_event, list_events, check_event_conflicts, propose_daily_plan, get_preferences, save_preference, list_inbox_suggestions, email_question, *build_document_tools(), *build_productivity_tools(db), *build_memory_tools(db)]


