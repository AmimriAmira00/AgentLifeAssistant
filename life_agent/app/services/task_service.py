from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.database.models import ActivityLog, Task, utcnow

PRIORITIES = {"low", "medium", "high", "urgent"}

def _log(db: Session, action: str, task: Task) -> None:
    db.add(ActivityLog(action=action, entity_type="task", entity_id=str(task.id), detail=task.title))

def create_task(db: Session, title: str, description: str | None = None, priority: str = "medium", due_at: datetime | None = None, parent_id: int | None = None) -> Task:
    title = title.strip()
    if not title or len(title) > 240: raise ValueError("Task title must be 1–240 characters.")
    if priority not in PRIORITIES: raise ValueError("Priority must be low, medium, high, or urgent.")
    if due_at is not None and due_at.tzinfo is None: due_at = due_at.replace(tzinfo=timezone.utc)
    if parent_id is not None and db.get(Task, parent_id) is None: raise ValueError("Parent task not found.")
    task = Task(title=title, description=description, priority=priority, due_at=due_at, parent_id=parent_id)
    db.add(task); db.flush(); _log(db, "task.created", task); db.commit(); db.refresh(task)
    return task

def get_tasks(db: Session, status: str | None = None, include_completed: bool = False) -> list[Task]:
    query = select(Task).order_by(Task.due_at.is_(None), Task.due_at, Task.created_at)
    if status: query = query.where(Task.status == status)
    elif not include_completed: query = query.where(Task.status != "completed")
    return list(db.scalars(query).all())

def update_task(db: Session, task_id: int, **changes) -> Task:
    task = db.get(Task, task_id)
    if task is None: raise ValueError("Task not found.")
    allowed = {"title", "description", "priority", "due_at", "status"}
    for key, value in changes.items():
        if key not in allowed: raise ValueError(f"Cannot update {key}.")
        if key == "title" and (not value or len(value.strip()) > 240): raise ValueError("Task title must be 1–240 characters.")
        if key == "priority" and value not in PRIORITIES: raise ValueError("Invalid priority.")
        if key == "status" and value not in {"pending", "in_progress", "completed"}: raise ValueError("Invalid task status.")
        if key == "due_at" and value is not None and value.tzinfo is None: value = value.replace(tzinfo=timezone.utc)
        setattr(task, key, value.strip() if key == "title" else value)
    task.updated_at = utcnow(); _log(db, "task.updated", task); db.commit(); db.refresh(task)
    return task

def complete_task(db: Session, task_id: int) -> Task:
    return update_task(db, task_id, status="completed")

def delete_task(db: Session, task_id: int) -> None:
    task = db.get(Task, task_id)
    if task is None: raise ValueError("Task not found.")
    db.add(ActivityLog(action="task.deleted", entity_type="task", entity_id=str(task.id), detail=task.title))
    db.delete(task); db.commit()

def get_overdue_tasks(db: Session, now: datetime | None = None) -> list[Task]:
    now = now or datetime.now(timezone.utc)
    return [t for t in get_tasks(db) if t.due_at and _aware(t.due_at) < now and t.status != "completed"]

def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt

def split_task(db: Session, task_id: int, subtasks: list[str]) -> list[Task]:
    if not subtasks or len(subtasks) > 20: raise ValueError("Provide 1–20 subtasks.")
    parent = db.get(Task, task_id)
    if parent is None: raise ValueError("Task not found.")
    return [create_task(db, title=s, priority=parent.priority, parent_id=task_id) for s in subtasks]
