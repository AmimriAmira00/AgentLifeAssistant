import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from langchain_core.messages import HumanMessage, AIMessage
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.agent.graph import run_agent
from app.config import settings
from app.api.schemas import AppSettingsUpdate, ChatRequest, ConfirmRequest, EventCreate, EventUpdate, PlanApplyChanges, PlanApproval, PreferenceUpdate, ReminderCreate, TaskCreate, TaskUpdate
from app.api.routes import (
    documents as document_routes,
    integrations as integration_routes,
    integrations_registry as integrations_registry_routes,
    email_integrations as email_integrations_routes,
    inbox as inbox_routes,
    calendar_integrations as calendar_integrations_routes,
    notifications as notification_routes,
    productivity as productivity_routes,
    phase4 as phase4_routes,
)
from app.database.database import SessionLocal, get_db, init_db
from app.database.models import ActivityLog, CalendarEvent, Conversation, Message, PendingAction, Reminder, Task, UserPreference
from app.services import auth_service, calendar_service, google_sync_service, planning_service, task_service, reminder_service, notification_service, security_service, work_preferences_service
from app.services.llm_service import chat_provider, chat_provider_label, chat_unavailable_message, embedding_provider, embedding_provider_label, message_text

app = FastAPI(title="Life Agent", version="0.4.0")
app.include_router(document_routes.router)
app.include_router(integration_routes.router)
app.include_router(integrations_registry_routes.router)
app.include_router(email_integrations_routes.router)
app.include_router(inbox_routes.router)
app.include_router(calendar_integrations_routes.router)
app.include_router(notification_routes.router)
app.include_router(productivity_routes.router)
app.include_router(phase4_routes.router)
# Restrict cross-origin access to the local UIs (prevents DNS-rebinding / drive-by calls).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:8000", "http://localhost:8000", "http://127.0.0.1:8501", "http://localhost:8501"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Life-Agent-Token"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
web_dir = Path(__file__).resolve().parents[1] / "web"
app.mount("/assets", StaticFiles(directory=web_dir / "assets"), name="assets")


@app.middleware("http")
async def local_auth_middleware(request: Request, call_next):
    """Enforce local authentication on all app/API routes when enabled."""
    path = request.url.path
    request.state.actor = "local"
    public_auth_paths = {"/api/auth/status", "/api/auth/login", "/api/auth/logout"}
    if not auth_service.auth_enabled() or path in public_auth_paths or path == "/api/health" or path == "/login":
        return await call_next(request)
    if path.startswith("/api/") or path == "/" or path.startswith("/assets/"):
        db = SessionLocal()
        try:
            actor = auth_service.validate_session(db, auth_service._extract_token(request))
        finally:
            db.close()
        if actor is None:
            if path.startswith("/api/"):
                return JSONResponse(status_code=401, content={"detail": "Authentication required. Sign in at /login."})
            return RedirectResponse(url="/login", status_code=303)
        request.state.actor = actor
    return await call_next(request)


def _audit(action: str, **kwargs):
    db = SessionLocal()
    try:
        return security_service.audit(db, action, **kwargs)
    finally:
        db.close()


def _run_notification_checks():
    from app.database.database import SessionLocal
    db = SessionLocal()
    try:
        notification_service.check_and_enqueue(db)
        notification_service.send_pending(db)
    finally:
        db.close()


@app.on_event("startup")
def startup():
    init_db()
    reminder_service.start_scheduler()
    google_sync_service.start_polling(reminder_service.scheduler)
    # Deterministic notification scheduler (no LLM). Runs every 10 minutes.
    try:
        from apscheduler.triggers.interval import IntervalTrigger
        reminder_service.scheduler.add_job(_run_notification_checks, IntervalTrigger(minutes=10), id="notifications-check", replace_existing=True)
        from app.services import proactive_service
        reminder_service.scheduler.add_job(_run_proactive_scan, IntervalTrigger(minutes=30), id="proactive-scan", replace_existing=True)
    except Exception:
        pass


def _run_proactive_scan():
    from app.database.database import SessionLocal
    from app.services import proactive_service
    db = SessionLocal()
    try:
        if proactive_service.enabled(db):
            proactive_service.detect_opportunities(db, days=7)
            proactive_service.maybe_notify(db)
    except Exception:
        pass
    finally:
        db.close()


@app.on_event("shutdown")
def shutdown():
    try:
        if reminder_service.scheduler.running:
            reminder_service.scheduler.shutdown(wait=False)
    except Exception:
        pass


@app.get("/", include_in_schema=False)
def web_app():
    return FileResponse(web_dir / "index.html")


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(web_dir / "login.html")

def to_task(task: Task) -> dict:
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "priority": task.priority,
        "status": task.status,
        "due_at": task.due_at.isoformat() if task.due_at else None,
        "start_at": task.start_at.isoformat() if task.start_at else None,
        "estimated_minutes": task.estimated_minutes,
        "actual_minutes": task.actual_minutes,
        "category": task.category,
        "progress": task.progress,
        "recurrence": task.recurrence,
        "depends_on_task_id": task.depends_on_task_id,
        "energy_level": task.energy_level,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "parent_id": task.parent_id,
        "project_id": task.project_id,
        "postponed_count": int(task.postponed_count or 0),
        "last_postponed_at": task.last_postponed_at.isoformat() if task.last_postponed_at else None,
        "is_overdue": bool(task.due_at and task.status not in {"completed", "cancelled"} and task.due_at < datetime.now(timezone.utc)),
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }

def to_event(event: CalendarEvent) -> dict:
    return {
        "id": event.id,
        "title": event.title,
        "description": event.description,
        "start_at": event.start_at.isoformat(),
        "end_at": event.end_at.isoformat(),
        "location": event.location,
        "source": event.source,
        "source_provider": getattr(event, "source_provider", None),
        "is_flexible": event.is_flexible,
        "is_read_only": event.source != "local",
        "external_id": event.external_id,
    }

def to_reminder(reminder: Reminder) -> dict:
    return {"id": reminder.id, "title": reminder.title, "remind_at": reminder.remind_at.isoformat(), "recurrence": reminder.recurrence, "is_active": reminder.is_active}

def parse_day(day: str | None) -> date:
    from datetime import date
    if day:
        return date.fromisoformat(day)
    return datetime.now(ZoneInfo(settings.timezone)).date()

def day_window(day: str | None) -> tuple[datetime, datetime]:
    parsed = parse_day(day)
    zone = ZoneInfo(settings.timezone)
    start = datetime.combine(parsed, time.min, tzinfo=zone)
    return start, start + timedelta(days=1)

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "llm_provider": chat_provider(),
        "llm_label": chat_provider_label(),
        "embedding_provider": embedding_provider(),
        "embedding_label": embedding_provider_label(),
        "google_sync": google_sync_service.status(),
    }

@app.get("/api/app-settings")
def get_app_settings():
    from app.services import app_settings_service
    return app_settings_service.public_settings()

@app.put("/api/app-settings")
def update_app_settings(data: AppSettingsUpdate):
    from app.services import app_settings_service
    payload = data.model_dump(exclude_none=True)
    # normalize empty optional strings
    for k in ("ollama_model", "ollama_base_url", "gemini_api_key", "gemini_model", "embedding_provider", "llm_provider"):
        if k in payload and isinstance(payload[k], str):
            payload[k] = payload[k].strip()
    # don't overwrite a saved key with an empty/placeholder value
    if not payload.get("gemini_api_key"):
        payload.pop("gemini_api_key", None)
    elif "AIza" in payload["gemini_api_key"] and len(payload["gemini_api_key"]) < 25:
        payload.pop("gemini_api_key", None)
    app_settings_service.save_settings(payload)
    _audit("settings.updated", detail="provider=" + str(payload.get("llm_provider") or "unchanged"))
    return {"ok": True, "settings": app_settings_service.public_settings(), "active": {
        "llm_provider": chat_provider(), "llm_label": chat_provider_label(),
        "embedding_provider": embedding_provider(), "embedding_label": embedding_provider_label(),
    }}

@app.get("/api/overview")
def overview(db: Session = Depends(get_db)):
    start, end = day_window(None)
    from app.services import habit_service, project_service, productivity_insights_service, proactive_service
    return {
        "proactive_open": len(proactive_service.list_insights(db, status="open", limit=200)),
        "pending_count": len(task_service.get_tasks(db)),
        "overdue": [to_task(t) for t in task_service.get_overdue_tasks(db)],
        "events": [to_event(e) for e in calendar_service.get_events(db, start, end)],
        "reminders": [to_reminder(r) for r in db.scalars(select(Reminder).order_by(Reminder.remind_at)).all()],
        "completed_count": len(task_service.get_tasks(db, status="completed")),
        "tasks": [to_task(t) for t in task_service.get_tasks(db)],
        "projects": project_service.list_project_summaries(db),
        "habits": habit_service.habit_summary(db),
        "insights": productivity_insights_service.generate_insights(db),
        "work_preferences": work_preferences_service.get_work_preferences(db),
    }

@app.post("/api/tasks", status_code=201)
def create_task(data: TaskCreate, db: Session = Depends(get_db)):
    try: return to_task(task_service.create_task(db, **data.model_dump()))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.get("/api/tasks")
def list_tasks(status: str | None = None, include_completed: bool = False, db: Session = Depends(get_db)):
    try: return [to_task(t) for t in task_service.get_tasks(db, status=status, include_completed=include_completed)]
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.patch("/api/tasks/{task_id}")
def update_task(task_id: int, data: TaskUpdate, db: Session = Depends(get_db)):
    try: return to_task(task_service.update_task(db, task_id, **data.model_dump(exclude_none=True)))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.post("/api/tasks/{task_id}/complete")
def complete_task(task_id: int, db: Session = Depends(get_db)):
    try: return to_task(task_service.complete_task(db, task_id))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.delete("/api/tasks/{task_id}")
def request_delete_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if task is None: raise HTTPException(404, "Task not found")
    action = PendingAction(action="delete_task", payload=json.dumps({"task_id": task_id, "title": task.title}))
    db.add(action); db.commit(); db.refresh(action)
    return {"confirmation_required": True, "pending_action_id": action.id, "message": f"Confirm deletion of task '{task.title}'"}

@app.post("/api/events", status_code=201)
def create_event(data: EventCreate, db: Session = Depends(get_db)):
    try: return to_event(calendar_service.create_event(db, **data.model_dump()))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.get("/api/events")
def list_events(start: datetime | None = None, end: datetime | None = None, db: Session = Depends(get_db)):
    return [to_event(e) for e in calendar_service.get_events(db, start, end)]

@app.patch("/api/events/{event_id}")
def update_event(event_id: int, data: EventUpdate, db: Session = Depends(get_db)):
    try: return to_event(calendar_service.update_event(db, event_id, **data.model_dump(exclude_none=True)))
    except ValueError as exc: raise HTTPException(400, str(exc)) from exc

@app.delete("/api/events/{event_id}")
def request_delete_event(event_id: int, db: Session = Depends(get_db)):
    event = db.get(CalendarEvent, event_id)
    if event is None: raise HTTPException(404, "Event not found")
    action = PendingAction(action="delete_event", payload=json.dumps({"event_id": event_id, "title": event.title}))
    db.add(action); db.commit(); db.refresh(action)
    return {"confirmation_required": True, "pending_action_id": action.id, "message": f"Confirm deletion of event '{event.title}'"}

@app.get("/api/pending-actions")
def list_pending(db: Session = Depends(get_db)):
    actions = db.scalars(select(PendingAction).where(PendingAction.status == "pending").order_by(PendingAction.created_at.desc())).all()
    return [{"id": a.id, "action": a.action, "payload": json.loads(a.payload), "created_at": a.created_at.isoformat()} for a in actions]

@app.post("/api/pending-actions/{action_id}/confirm")
def confirm_action(action_id: int, data: ConfirmRequest, db: Session = Depends(get_db)):
    action = db.get(PendingAction, action_id)
    if action is None or action.status != "pending": raise HTTPException(404, "Pending action not found")
    payload = json.loads(action.payload)
    if not data.approved:
        action.status = "cancelled"; db.commit(); return {"ok": True, "status": "cancelled"}
    try:
        if action.action == "delete_task": task_service.delete_task(db, payload["task_id"])
        elif action.action == "delete_event": calendar_service.delete_event(db, payload["event_id"])
        elif action.action == "delete_document":
            from app.services import document_service
            document_service.delete_document(db, payload["document_id"])
        else: raise HTTPException(400, "Unknown action")
    except ValueError as exc:
        db.rollback(); raise HTTPException(400, str(exc)) from exc
    action = db.get(PendingAction, action_id)
    action.status = "confirmed"; db.commit()
    security_service.audit(db, "action.confirmed", target_type="pending_action", target_id=str(action_id), detail=action.action)
    return {"ok": True, "status": "confirmed"}

@app.post("/api/chat")
def chat(request: ChatRequest, db: Session = Depends(get_db)):
    conversation = db.get(Conversation, request.conversation_id) if request.conversation_id else None
    if conversation is None:
        conversation = Conversation(title=request.message[:60]); db.add(conversation); db.commit(); db.refresh(conversation)
    db.add(Message(conversation_id=conversation.id, role="user", content=request.message)); db.commit(); db.refresh(conversation)
    messages = []
    for row in conversation.messages[-20:]:
        messages.append(HumanMessage(content=row.content) if row.role == "user" else AIMessage(content=row.content))
    try:
        result = run_agent(db, messages)
        reply = message_text(result["messages"][-1])
    except Exception as exc:
        reply = chat_unavailable_message(exc)
    db.add(Message(conversation_id=conversation.id, role="assistant", content=reply)); conversation.updated_at = datetime.now(timezone.utc); db.commit()
    return {"conversation_id": conversation.id, "response": reply}

@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: int, db: Session = Depends(get_db)):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None: raise HTTPException(404, "Conversation not found")
    return {"id": conversation.id, "title": conversation.title, "messages": [{"role": m.role, "content": m.content, "created_at": m.created_at.isoformat()} for m in conversation.messages if m.role in {"user","assistant"}]}

@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, db: Session = Depends(get_db)):
    conversation = db.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(404, "Conversation not found")
    db.delete(conversation)
    db.commit()
    return {"ok": True}

@app.get("/api/activity")
def activity(limit: int = 50, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    rows = db.scalars(select(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(limit)).all()
    return [{"id": r.id, "action": r.action, "entity_type": r.entity_type, "entity_id": r.entity_id, "detail": r.detail, "created_at": r.created_at.isoformat()} for r in rows]

@app.get("/api/plan")
def get_plan(day: str | None = None, db: Session = Depends(get_db)):
    return planning_service.daily_plan(db, parse_day(day))

@app.post("/api/plan/approve")
def approve_plan(data: PlanApproval, db: Session = Depends(get_db)):
    try:
        saved = planning_service.approve_daily_plan(db, parse_day(data.day))
        return {"saved_count": len(saved), "events": [to_event(e) for e in saved]}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

@app.post("/api/plan/apply")
def apply_plan(data: PlanApplyChanges, db: Session = Depends(get_db)):
    try:
        result = planning_service.apply_plan_changes(
            db,
            parse_day(data.day),
            data.accepted_edit_ids,
            include_focus_blocks=data.include_focus_blocks,
        )
        return {
            "saved_count": len(result["created"]),
            "events": [to_event(e) for e in result["created"]],
            "edits_applied": result["edits_applied"],
            "warnings": result["warnings"],
        }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

@app.get("/api/preferences")
def get_preferences(db: Session = Depends(get_db)):
    rows = db.scalars(select(UserPreference).order_by(UserPreference.key)).all()
    return {r.key: r.value for r in rows}

@app.put("/api/preferences/{key}")
def set_preference(key: str, data: PreferenceUpdate, db: Session = Depends(get_db)):
    row = db.scalar(select(UserPreference).where(UserPreference.key == key))
    if row: row.value = data.value
    else: db.add(UserPreference(key=key, value=data.value))
    db.add(ActivityLog(action="preference.updated", entity_type="preference", entity_id=key, detail=data.value))
    work_preferences_service.apply_legacy_preference(db, key, data.value)
    db.commit()
    return {"ok": True, "key": key, "value": data.value}

@app.post("/api/reminders", status_code=201)
def create_reminder(data: ReminderCreate, db: Session = Depends(get_db)):
    try:
        reminder = reminder_service.create_reminder(db, data.title, data.remind_at, data.recurrence)
        return to_reminder(reminder)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

@app.get("/api/reminders")
def list_reminders(db: Session = Depends(get_db)):
    return [to_reminder(r) for r in db.scalars(select(Reminder).order_by(Reminder.remind_at.desc())).all()]

