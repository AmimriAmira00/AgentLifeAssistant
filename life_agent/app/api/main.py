import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from langchain_core.messages import HumanMessage, AIMessage
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.agent.graph import run_agent
from app.config import settings
from app.api.schemas import AppSettingsUpdate, ChatRequest, ConfirmRequest, EventCreate, EventUpdate, PlanApplyChanges, PlanApproval, PreferenceUpdate, ReminderCreate, TaskCreate, TaskUpdate
from app.api.routes import documents as document_routes, integrations as integration_routes
from app.database.database import get_db, init_db
from app.database.models import ActivityLog, CalendarEvent, Conversation, Message, PendingAction, Reminder, Task, UserPreference
from app.services import calendar_service, google_sync_service, planning_service, task_service, reminder_service
from app.services.llm_service import chat_provider, chat_provider_label, chat_unavailable_message, embedding_provider, embedding_provider_label, message_text
from app.services import app_settings_service

app = FastAPI(title="Life Agent API", version="0.2.0")
WEB_DIR = Path(__file__).resolve().parents[1] / "web"
app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")
app.include_router(document_routes.router)
app.include_router(integration_routes.router)

@app.get("/", include_in_schema=False)
def frontend():
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})

app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:8501", "http://127.0.0.1:8501"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

@app.on_event("startup")
def startup():
    init_db()
    reminder_service.start_scheduler()
    google_sync_service.start_polling(reminder_service.scheduler)

def task_dict(t): return {"id":t.id,"title":t.title,"description":t.description,"priority":t.priority,"status":t.status,"due_at":t.due_at,"parent_id":t.parent_id,"created_at":t.created_at,"updated_at":t.updated_at}
def event_dict(e): return {"id":e.id,"title":e.title,"description":e.description,"start_at":e.start_at,"end_at":e.end_at,"location":e.location,"source":e.source,"external_id":e.external_id,"is_flexible":e.is_flexible}

@app.get("/api/health")
def health():
    return {
        "status":"ok",
        "llm_provider": chat_provider(),
        "llm_label": chat_provider_label(),
        "embedding_provider": embedding_provider(),
        "embedding_label": embedding_provider_label(),
    }

@app.get("/api/app-settings")
def get_app_settings():
    return app_settings_service.public_settings()

@app.put("/api/app-settings")
def update_app_settings(data: AppSettingsUpdate):
    updates = data.model_dump(exclude_unset=True)
    provider = updates.get("llm_provider")
    if provider is not None and provider not in {"ollama", "gemini"}:
        raise HTTPException(400, "llm_provider must be 'ollama' or 'gemini'")
    emb = updates.get("embedding_provider")
    if emb is not None and emb not in {"", "ollama", "gemini"}:
        raise HTTPException(400, "embedding_provider must be empty, 'ollama', or 'gemini'")
    saved = app_settings_service.save_settings(updates)
    return {
        "ok": True,
        "settings": app_settings_service.public_settings(),
        "active": {
            "llm_provider": chat_provider(),
            "llm_label": chat_provider_label(),
            "embedding_provider": embedding_provider(),
            "embedding_label": embedding_provider_label(),
        },
    }

@app.get("/api/tasks")
def list_tasks(status: str | None = None, include_completed: bool = False, db: Session = Depends(get_db)):
    return [task_dict(x) for x in task_service.get_tasks(db, status, include_completed)]

@app.post("/api/tasks")
def add_task(data: TaskCreate, db: Session = Depends(get_db)):
    try: return task_dict(task_service.create_task(db, **data.model_dump()))
    except ValueError as e: raise HTTPException(400, str(e))

@app.patch("/api/tasks/{task_id}")
def patch_task(task_id: int, data: TaskUpdate, db: Session = Depends(get_db)):
    try: return task_dict(task_service.update_task(db, task_id, **data.model_dump(exclude_unset=True)))
    except ValueError as e: raise HTTPException(404 if str(e)=="Task not found." else 400, str(e))

@app.post("/api/tasks/{task_id}/complete")
def mark_complete(task_id: int, db: Session = Depends(get_db)):
    try: return task_dict(task_service.complete_task(db, task_id))
    except ValueError as e: raise HTTPException(404, str(e))

@app.delete("/api/tasks/{task_id}")
def request_delete_task(task_id: int, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task: raise HTTPException(404, "Task not found")
    pending = PendingAction(action="delete_task", payload=json.dumps({"task_id":task_id,"title":task.title}))
    db.add(pending); db.commit(); db.refresh(pending)
    return {"confirmation_required":True,"pending_action_id":pending.id,"message":f"Confirm deletion of {task.title}"}

@app.get("/api/events")
def list_events(start: datetime | None = None, end: datetime | None = None, db: Session = Depends(get_db)):
    return [event_dict(x) for x in calendar_service.get_events(db, start, end)]

@app.post("/api/events")
def add_event(data: EventCreate, db: Session = Depends(get_db)):
    try: return event_dict(calendar_service.create_event(db, **data.model_dump()))
    except ValueError as e: raise HTTPException(409 if "conflict" in str(e).lower() else 400, str(e))

@app.patch("/api/events/{event_id}")
def patch_event(event_id: int, data: EventUpdate, db: Session = Depends(get_db)):
    try: return event_dict(calendar_service.update_event(db,event_id,**data.model_dump(exclude_unset=True)))
    except ValueError as e: raise HTTPException(404 if str(e)=="Calendar event not found." else 409,str(e))

@app.delete("/api/events/{event_id}")
def request_delete_event(event_id: int, db: Session = Depends(get_db)):
    event = db.get(CalendarEvent,event_id)
    if not event: raise HTTPException(404,"Event not found")
    pending=PendingAction(action="delete_event",payload=json.dumps({"event_id":event_id,"title":event.title}));db.add(pending);db.commit();db.refresh(pending)
    return {"confirmation_required":True,"pending_action_id":pending.id,"message":f"Confirm deletion of {event.title}"}

@app.get("/api/pending-actions")
def pending_actions(db: Session = Depends(get_db)):
    return [{"id":p.id,"action":p.action,"payload":json.loads(p.payload),"created_at":p.created_at} for p in db.scalars(select(PendingAction).where(PendingAction.status=="pending").order_by(PendingAction.created_at.desc())).all()]

@app.post("/api/pending-actions/{action_id}/confirm")
def confirm_action(action_id: int, data: ConfirmRequest, db: Session = Depends(get_db)):
    pending=db.get(PendingAction,action_id)
    if not pending or pending.status!="pending": raise HTTPException(404,"Pending action not found or already handled")
    if not data.approved:
        pending.status="rejected";db.commit();return {"status":"rejected"}
    payload=json.loads(pending.payload)
    try:
        if pending.action=="delete_task": task_service.delete_task(db,payload["task_id"])
        elif pending.action=="delete_event": calendar_service.delete_event(db,payload["event_id"])
        elif pending.action=="delete_document":
            from app.services import document_service
            document_service.delete_document(db,payload["document_id"])
        else: raise ValueError("Unsupported action")
        pending.status="approved";db.commit();return {"status":"completed"}
    except ValueError as e: pending.status="failed";db.commit();raise HTTPException(400,str(e))

@app.get("/api/overview")
def overview(db: Session = Depends(get_db)):
    today=datetime.now(ZoneInfo(settings.timezone)); tomorrow=(today+timedelta(days=1)).date()
    tasks=task_service.get_tasks(db,include_completed=True)
    events=calendar_service.get_events(db,datetime.combine(today.date(),time.min,tzinfo=today.tzinfo),datetime.combine(tomorrow,time.min,tzinfo=today.tzinfo))
    reminders=db.scalars(select(Reminder).where(Reminder.is_active==True).order_by(Reminder.remind_at)).all()
    return {"date":today.date().isoformat(),"pending_count":sum(t.status!="completed" for t in tasks),"completed_count":sum(t.status=="completed" for t in tasks),"overdue":[task_dict(t) for t in task_service.get_overdue_tasks(db)],"tasks":[task_dict(t) for t in tasks if t.status!="completed"],"events":[event_dict(e) for e in events],"reminders":[{"id":r.id,"title":r.title,"remind_at":r.remind_at,"is_active":r.is_active} for r in reminders]}

@app.get("/api/plan")
def get_plan(day: str | None = None, db: Session = Depends(get_db)):
    from datetime import date
    try: return planning_service.daily_plan(db,date.fromisoformat(day) if day else None)
    except ValueError as e: raise HTTPException(400,str(e))

@app.post("/api/plan/approve")
def approve_plan(data: PlanApproval, db: Session=Depends(get_db)):
    from datetime import date
    try:
        day=date.fromisoformat(data.day) if data.day else None
        created=planning_service.approve_daily_plan(db,day)
        return {"saved_count":len(created),"events":[event_dict(e) for e in created]}
    except ValueError as e: raise HTTPException(409,str(e))

@app.post("/api/plan/apply")
def apply_plan(data: PlanApplyChanges, db: Session=Depends(get_db)):
    from datetime import date
    try:
        day=date.fromisoformat(data.day) if data.day else None
        result=planning_service.apply_plan_changes(
            db, day, data.accepted_edit_ids, data.include_focus_blocks
        )
        return {
            "saved_count":len(result["created"]),
            "events":[event_dict(e) for e in result["created"]],
            "edits_applied":result["edits_applied"],
        }
    except ValueError as e: raise HTTPException(409,str(e))

@app.get("/api/activity")
def activity(limit: int=100, db: Session=Depends(get_db)):
    return [{"id":a.id,"action":a.action,"entity_type":a.entity_type,"entity_id":a.entity_id,"detail":a.detail,"created_at":a.created_at} for a in db.scalars(select(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(min(limit,500))).all()]

@app.get("/api/reminders")
def list_reminders(db: Session=Depends(get_db)):
    rows=db.scalars(select(Reminder).order_by(Reminder.remind_at)).all()
    return [{"id":r.id,"title":r.title,"remind_at":r.remind_at,"recurrence":r.recurrence,"is_active":r.is_active} for r in rows]

@app.post("/api/reminders")
def add_reminder(data: ReminderCreate, db: Session=Depends(get_db)):
    try:
        row=reminder_service.create_reminder(db,data.title,data.remind_at,data.recurrence)
        return {"id":row.id,"title":row.title,"remind_at":row.remind_at,"recurrence":row.recurrence,"is_active":row.is_active}
    except ValueError as e: raise HTTPException(400,str(e))

@app.get("/api/preferences")
def preferences(db: Session=Depends(get_db)):
    return {p.key:p.value for p in db.scalars(select(UserPreference)).all()}

@app.put("/api/preferences/{key}")
def set_preference(key: str, data: PreferenceUpdate, db: Session=Depends(get_db)):
    row=db.scalar(select(UserPreference).where(UserPreference.key==key))
    if row: row.value=data.value
    else: db.add(UserPreference(key=key,value=data.value))
    db.commit();return {"key":key,"value":data.value}

@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id:int, db:Session=Depends(get_db)):
    c=db.get(Conversation,conversation_id)
    if not c: raise HTTPException(404,"Conversation not found")
    return {"id":c.id,"title":c.title,"messages":[{"role":m.role,"content":m.content,"created_at":m.created_at} for m in c.messages]}

@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: int, db: Session = Depends(get_db)):
    conversation = db.get(Conversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "Conversation not found")
    db.delete(conversation)
    db.commit()
    return {"ok": True}


@app.post("/api/chat")
def chat(data: ChatRequest, db: Session=Depends(get_db)):
    conversation=db.get(Conversation,data.conversation_id) if data.conversation_id else None
    if data.conversation_id and conversation is None: raise HTTPException(404,"Conversation not found")
    if conversation is None:
        conversation=Conversation(title=data.message[:80]);db.add(conversation);db.commit();db.refresh(conversation)
    history=[HumanMessage(content=m.content) if m.role=="user" else AIMessage(content=m.content) for m in conversation.messages[-24:]]
    db.add(Message(conversation_id=conversation.id,role="user",content=data.message));db.commit()
    try:
        result=run_agent(db,history+[HumanMessage(content=data.message)])
        response=message_text(result["messages"][-1])
    except Exception as e:
        db.rollback()
        raise HTTPException(503, chat_unavailable_message()) from e
    db.add(Message(conversation_id=conversation.id,role="assistant",content=response));db.commit()
    return {"conversation_id":conversation.id,"response":response}
