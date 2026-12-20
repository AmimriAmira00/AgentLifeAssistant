import json
from datetime import datetime
from langchain_core.tools import tool
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.database.models import CalendarEvent, PendingAction, Task, UserPreference
from app.services import task_service, calendar_service, planning_service
from app.agent.tools.documents import build_document_tools

def _parse_datetime(value: str | None) -> datetime | None:
    if value is None or not value.strip(): return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None: raise ValueError("Include a timezone offset or use an ISO date-time with timezone.")
    return parsed

def build_tools(db: Session):
    @tool
    def add_task(title: str, description: str = "", priority: str = "medium", due_at: str = "") -> str:
        """Create an ordinary task. due_at must be an ISO-8601 datetime with timezone; omit if no deadline."""
        try:
            row = task_service.create_task(db, title, description or None, priority.lower(), _parse_datetime(due_at))
            return json.dumps({"ok": True, "task": {"id": row.id, "title": row.title, "priority": row.priority, "due_at": row.due_at.isoformat() if row.due_at else None}})
        except Exception as exc: return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def get_tasks(status: str = "") -> str:
        """List tasks. Optionally filter by pending, in_progress, or completed."""
        try:
            rows = task_service.get_tasks(db, status=status or None, include_completed=status == "completed")
            return json.dumps([{"id": t.id, "title": t.title, "status": t.status, "priority": t.priority, "due_at": t.due_at.isoformat() if t.due_at else None} for t in rows])
        except Exception as exc: return json.dumps({"error": str(exc)})

    @tool
    def update_task(task_id: int, title: str = "", description: str = "", priority: str = "", due_at: str = "", status: str = "") -> str:
        """Update a task by ID; only supplied non-empty fields are changed. Use due_at='none' to clear its deadline."""
        changes = {k: v for k, v in {"title": title, "description": description, "priority": priority, "status": status}.items() if v}
        if due_at: changes["due_at"] = None if due_at.lower() == "none" else _parse_datetime(due_at)
        try:
            row = task_service.update_task(db, task_id, **changes)
            return json.dumps({"ok": True, "id": row.id, "title": row.title, "status": row.status})
        except Exception as exc: return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def complete_task(task_id: int) -> str:
        """Mark a task completed by ID."""
        try:
            row = task_service.complete_task(db, task_id); return json.dumps({"ok": True, "id": row.id, "status": row.status})
        except Exception as exc: return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def delete_task(task_id: int) -> str:
        """Request deletion of a task. Deletion is NOT performed until the user confirms in the app."""
        try:
            task = db.get(Task, task_id)
            if task is None: return json.dumps({"ok": False, "error": "Task not found"})
            action = PendingAction(action="delete_task", payload=json.dumps({"task_id": task_id, "title": task.title}))
            db.add(action); db.commit()
            return json.dumps({"confirmation_required": True, "pending_action_id": action.id, "message": f"Confirm deletion of '{task.title}' in the app."})
        except Exception as exc: return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def split_task(task_id: int, subtasks: list[str]) -> str:
        """Break an existing task into one to twenty named subtasks."""
        try:
            rows=task_service.split_task(db,task_id,subtasks)
            return json.dumps({"ok":True,"subtasks":[{"id":t.id,"title":t.title,"parent_id":t.parent_id} for t in rows]})
        except Exception as exc: return json.dumps({"ok":False,"error":str(exc)})

    @tool
    def get_overdue_tasks() -> str:
        """List overdue, unfinished tasks."""
        try: return json.dumps([{"id": t.id, "title": t.title, "due_at": t.due_at.isoformat()} for t in task_service.get_overdue_tasks(db)])
        except Exception as exc: return json.dumps({"error": str(exc)})

    @tool
    def schedule_event(title: str, start_at: str, end_at: str, description: str = "", location: str = "") -> str:
        """Schedule a calendar event. Start and end must be explicit ISO-8601 datetimes with timezone. Never infer missing times."""
        try:
            start, end = _parse_datetime(start_at), _parse_datetime(end_at)
            if not start or not end: raise ValueError("Both start_at and end_at are required.")
            row = calendar_service.create_event(db, title, start, end, description or None, location or None)
            return json.dumps({"ok": True, "id": row.id, "title": row.title, "start_at": row.start_at.isoformat()})
        except Exception as exc: return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def get_events(start_at: str = "", end_at: str = "") -> str:
        """List calendar events, optionally within ISO-8601 start and end boundaries."""
        try:
            rows = calendar_service.get_events(db, _parse_datetime(start_at), _parse_datetime(end_at))
            return json.dumps([{"id": e.id, "title": e.title, "start_at": e.start_at.isoformat(), "end_at": e.end_at.isoformat()} for e in rows])
        except Exception as exc: return json.dumps({"error": str(exc)})

    @tool
    def check_conflicts(start_at: str, end_at: str) -> str:
        """Check whether a proposed time interval overlaps existing calendar events."""
        try:
            start, end = _parse_datetime(start_at), _parse_datetime(end_at)
            if not start or not end: raise ValueError("Both dates are required.")
            conflicts = calendar_service.check_conflicts(db, start, end)
            return json.dumps({"has_conflict": bool(conflicts), "events": [e.title for e in conflicts]})
        except Exception as exc: return json.dumps({"error": str(exc)})

    @tool
    def update_event(event_id: int, title: str = "", start_at: str = "", end_at: str = "", description: str = "", location: str = "") -> str:
        """Update an existing calendar event. Provide timezone-aware ISO-8601 values for any changed times."""
        changes = {k:v for k,v in {"title":title,"description":description,"location":location}.items() if v}
        try:
            if start_at: changes["start_at"]=_parse_datetime(start_at)
            if end_at: changes["end_at"]=_parse_datetime(end_at)
            row=calendar_service.update_event(db,event_id,**changes)
            return json.dumps({"ok":True,"id":row.id,"title":row.title,"start_at":row.start_at.isoformat(),"end_at":row.end_at.isoformat()})
        except Exception as exc: return json.dumps({"ok":False,"error":str(exc)})

    @tool
    def delete_event(event_id: int) -> str:
        """Request deletion of a calendar event. It is not deleted until the user confirms in the app."""
        try:
            event=db.get(CalendarEvent,event_id)
            if event is None: return json.dumps({"ok":False,"error":"Calendar event not found"})
            action=PendingAction(action="delete_event",payload=json.dumps({"event_id":event_id,"title":event.title}))
            db.add(action);db.commit()
            return json.dumps({"confirmation_required":True,"pending_action_id":action.id,"message":f"Confirm deletion of '{event.title}' in the app."})
        except Exception as exc: return json.dumps({"ok":False,"error":str(exc)})

    @tool
    def plan_my_day(day: str = "") -> str:
        """Build a proposed daily plan around existing events and task priorities. Does not change the calendar."""
        try:
            from datetime import date
            result = planning_service.daily_plan(db, date.fromisoformat(day) if day else None)
            return json.dumps({"date": result["date"], "events": [{"title":e.title,"start":e.start_at.isoformat(),"end":e.end_at.isoformat()} for e in result["events"]], "suggested_tasks": result["suggested_tasks"], "unscheduled_tasks": [t.title for t in result["unscheduled_tasks"]], "approaching_deadlines": [t.title for t in result["approaching_deadlines"]], "explanation": result["explanation"]})
        except Exception as exc: return json.dumps({"error": str(exc)})

    @tool
    def save_preference(key: str, value: str) -> str:
        """Save an explicitly stated persistent preference, such as working hours or preferred language."""
        try:
            row = db.scalar(select(UserPreference).where(UserPreference.key == key.strip().lower()))
            if row: row.value = value
            else: db.add(UserPreference(key=key.strip().lower(), value=value))
            db.commit(); return json.dumps({"ok": True, "key": key, "value": value})
        except Exception as exc: return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def get_preferences() -> str:
        """Retrieve saved personal preferences; do not assume preferences not listed."""
        return json.dumps({p.key: p.value for p in db.scalars(select(UserPreference)).all()})

    return [add_task, get_tasks, update_task, complete_task, delete_task, split_task, get_overdue_tasks, schedule_event, get_events, check_conflicts, update_event, delete_event, plan_my_day, save_preference, get_preferences] + build_document_tools()
