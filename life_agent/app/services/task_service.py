from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.database.models import ActivityLog, Project, Task, utcnow

PRIORITIES = {"low", "medium", "high", "urgent"}
STATUSES = {"pending", "in_progress", "completed", "cancelled", "blocked"}
ENERGY_LEVELS = {"low", "medium", "high"}


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _normalize_due(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        # Naive datetimes are ambiguous; require timezone to avoid silent scheduling errors.
        raise ValueError("Datetime values must include a timezone.")
    return dt.astimezone(timezone.utc)


def _log(db: Session, action: str, task: Task, detail: str | None = None) -> None:
    db.add(ActivityLog(action=action, entity_type="task", entity_id=str(task.id), detail=detail or task.title))


def _validate_title(title: str) -> str:
    title = (title or "").strip()
    if not title or len(title) > 240:
        raise ValueError("Task title must be 1-240 characters.")
    return title


def _validate_priority(priority: str) -> str:
    value = (priority or "medium").strip().lower()
    if value not in PRIORITIES:
        raise ValueError("Priority must be low, medium, high, or urgent.")
    return value


def _validate_status(status: str) -> str:
    value = (status or "pending").strip().lower()
    if value not in STATUSES:
        raise ValueError("Invalid task status.")
    return value


def _validate_energy(energy_level: str) -> str:
    value = (energy_level or "medium").strip().lower()
    if value not in ENERGY_LEVELS:
        raise ValueError("Energy level must be low, medium, or high.")
    return value


def _validate_minutes(value: int | None, field: str, *, allow_zero: bool) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int):
        raise ValueError(f"{field} must be a whole number of minutes.")
    if allow_zero:
        if value < 0:
            raise ValueError(f"{field} cannot be negative.")
    elif value <= 0:
        raise ValueError(f"{field} must be greater than zero.")
    return value


def _validate_progress(value: int) -> int:
    if not isinstance(value, int) or value < 0 or value > 100:
        raise ValueError("Progress must be an integer between 0 and 100.")
    return value


def _validate_recurrence(recurrence: str | None) -> str | None:
    if recurrence is None:
        return None
    value = recurrence.strip()
    if not value:
        return None
    if value.startswith("every:"):
        minutes = value.split(":", 1)[1]
        if minutes.isdigit() and int(minutes) > 0:
            return value
    raise ValueError("Recurrence must be empty or 'every:<minutes>' with a positive whole number.")


def _validate_dependency(db: Session, task_id: int | None, depends_on_task_id: int | None) -> int | None:
    if depends_on_task_id is None:
        return None
    if task_id is not None and depends_on_task_id == task_id:
        raise ValueError("A task cannot depend on itself.")
    dep = db.get(Task, depends_on_task_id)
    if dep is None:
        raise ValueError("Dependency task not found.")
    # Prevent simple cycles.
    seen = {task_id} if task_id is not None else set()
    cursor = dep
    while cursor is not None and cursor.depends_on_task_id is not None:
        if cursor.depends_on_task_id in seen:
            raise ValueError("Task dependency would create a cycle.")
        seen.add(cursor.id)
        cursor = db.get(Task, cursor.depends_on_task_id)
    return depends_on_task_id


def _validate_project(db: Session, project_id: int | None) -> int | None:
    if project_id is None:
        return None
    if not isinstance(project_id, int) or isinstance(project_id, bool):
        raise ValueError("Project id must be a whole number.")
    project = db.get(Project, project_id)
    if project is None:
        raise ValueError("Project not found.")
    return project_id


def _apply_status_side_effects(task: Task, status: str) -> None:
    if status == "completed":
        task.status = "completed"
        task.progress = 100
        task.completed_at = task.completed_at or utcnow()
    else:
        task.status = status
        if status in {"pending", "in_progress", "blocked"} and task.progress == 100:
            task.progress = 0
        if status != "completed":
            task.completed_at = None


def create_task(
    db: Session,
    title: str,
    description: str | None = None,
    priority: str = "medium",
    due_at: datetime | None = None,
    parent_id: int | None = None,
    *,
    start_at: datetime | None = None,
    estimated_minutes: int | None = None,
    actual_minutes: int | None = None,
    category: str | None = None,
    progress: int = 0,
    recurrence: str | None = None,
    depends_on_task_id: int | None = None,
    energy_level: str = "medium",
    status: str = "pending",
    project_id: int | None = None,
) -> Task:
    title = _validate_title(title)
    priority = _validate_priority(priority)
    status = _validate_status(status)
    energy_level = _validate_energy(energy_level)
    due_at = _normalize_due(due_at)
    start_at = _normalize_due(start_at)
    estimated_minutes = _validate_minutes(estimated_minutes, "Estimated minutes", allow_zero=False)
    actual_minutes = _validate_minutes(actual_minutes, "Actual minutes", allow_zero=True)
    progress = _validate_progress(progress)
    recurrence = _validate_recurrence(recurrence)
    category = category.strip() if isinstance(category, str) and category.strip() else None
    if category and len(category) > 80:
        raise ValueError("Category must be 80 characters or fewer.")
    if start_at and due_at and start_at > due_at:
        raise ValueError("Task start time must be before or equal to the deadline.")
    if parent_id is not None and db.get(Task, parent_id) is None:
        raise ValueError("Parent task not found.")
    depends_on_task_id = _validate_dependency(db, None, depends_on_task_id)
    project_id = _validate_project(db, project_id)

    # Duplicate protection: avoid accidental double-submit creating identical active tasks.
    existing = db.scalar(
        select(Task).where(
            Task.title == title,
            Task.status != "completed",
            Task.due_at == due_at,
            Task.parent_id == parent_id,
            Task.project_id == project_id,
        )
    )
    if existing is not None:
        return existing

    task = Task(
        title=title,
        description=(description.strip() if isinstance(description, str) and description.strip() else None),
        priority=priority,
        due_at=due_at,
        start_at=start_at,
        estimated_minutes=estimated_minutes,
        actual_minutes=actual_minutes,
        category=category,
        progress=progress,
        recurrence=recurrence,
        depends_on_task_id=depends_on_task_id,
        energy_level=energy_level,
        parent_id=parent_id,
        project_id=project_id,
    )
    _apply_status_side_effects(task, status)
    db.add(task)
    try:
        db.flush()
        _log(db, "task.created", task)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(task)
    return task


def get_tasks(db: Session, status: str | None = None, include_completed: bool = False) -> list[Task]:
    query = select(Task).order_by(Task.due_at.is_(None), Task.due_at, Task.priority.desc(), Task.created_at)
    if status:
        query = query.where(Task.status == _validate_status(status))
    elif not include_completed:
        query = query.where(Task.status != "completed")
    return list(db.scalars(query).all())


def get_task(db: Session, task_id: int) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise ValueError("Task not found.")
    return task


def update_task(db: Session, task_id: int, **changes) -> Task:
    task = get_task(db, task_id)
    allowed = {
        "title", "description", "priority", "due_at", "status", "start_at",
        "estimated_minutes", "actual_minutes", "category", "progress",
        "recurrence", "depends_on_task_id", "energy_level", "project_id",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"Cannot update: {', '.join(sorted(unknown))}.")

    if "title" in changes and changes["title"] is not None:
        task.title = _validate_title(changes["title"])
    if "description" in changes:
        desc = changes["description"]
        task.description = desc.strip() if isinstance(desc, str) and desc.strip() else None
    if "priority" in changes and changes["priority"] is not None:
        task.priority = _validate_priority(changes["priority"])
    if "due_at" in changes:
        task.due_at = _normalize_due(changes["due_at"])
    if "start_at" in changes:
        task.start_at = _normalize_due(changes["start_at"])
    if "estimated_minutes" in changes:
        task.estimated_minutes = _validate_minutes(changes["estimated_minutes"], "Estimated minutes", allow_zero=False)
    if "actual_minutes" in changes:
        task.actual_minutes = _validate_minutes(changes["actual_minutes"], "Actual minutes", allow_zero=True)
    if "category" in changes:
        category = changes["category"]
        category = category.strip() if isinstance(category, str) and category.strip() else None
        if category and len(category) > 80:
            raise ValueError("Category must be 80 characters or fewer.")
        task.category = category
    if "progress" in changes and changes["progress"] is not None:
        task.progress = _validate_progress(changes["progress"])
    if "recurrence" in changes:
        task.recurrence = _validate_recurrence(changes["recurrence"])
    if "depends_on_task_id" in changes:
        task.depends_on_task_id = _validate_dependency(db, task.id, changes["depends_on_task_id"])
    if "energy_level" in changes and changes["energy_level"] is not None:
        task.energy_level = _validate_energy(changes["energy_level"])
    if "project_id" in changes:
        task.project_id = _validate_project(db, changes["project_id"])

    if task.start_at and task.due_at and task.start_at > task.due_at:
        raise ValueError("Task start time must be before or equal to the deadline.")

    if "status" in changes and changes["status"] is not None:
        _apply_status_side_effects(task, _validate_status(changes["status"]))
    elif task.progress == 100 and task.status != "completed":
        _apply_status_side_effects(task, "completed")

    if task.depends_on_task_id:
        dep = db.get(Task, task.depends_on_task_id)
        if dep and dep.status != "completed" and task.status in {"in_progress", "completed"}:
            raise ValueError("Cannot start or complete a task before its dependency is completed.")

    task.updated_at = utcnow()
    _log(db, "task.updated", task)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(task)
    return task


def complete_task(db: Session, task_id: int) -> Task:
    task = get_task(db, task_id)
    if task.depends_on_task_id:
        dep = db.get(Task, task.depends_on_task_id)
        if dep and dep.status != "completed":
            raise ValueError("Cannot complete a task before its dependency is completed.")
    _apply_status_side_effects(task, "completed")
    task.updated_at = utcnow()
    _log(db, "task.completed", task)

    next_task = None
    if task.recurrence and task.due_at:
        # Create the next occurrence only when completing a recurring task.
        next_due = _next_recurrence(task.due_at, task.recurrence)
        if next_due is not None:
            existing_next = db.scalar(
                select(Task).where(Task.title == task.title, Task.due_at == next_due, Task.status != "completed")
            )
            if existing_next is None:
                next_task = Task(
                    title=task.title,
                    description=task.description,
                    priority=task.priority,
                    due_at=next_due,
                    start_at=(task.start_at + (next_due - task.due_at)) if task.start_at and task.due_at else None,
                    estimated_minutes=task.estimated_minutes,
                    category=task.category,
                    recurrence=task.recurrence,
                    energy_level=task.energy_level,
                    parent_id=task.parent_id,
                    project_id=task.project_id,
                    depends_on_task_id=None,
                    status="pending",
                    progress=0,
                )
                db.add(next_task)
                db.flush()
                _log(db, "task.recurrence_created", next_task, f"Next occurrence for '{task.title}'")

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(task)
    return task


def _next_recurrence(due_at: datetime, recurrence: str) -> datetime | None:
    value = (recurrence or "").strip()
    if value.startswith("every:"):
        minutes = value.split(":", 1)[1]
        if minutes.isdigit() and int(minutes) > 0:
            from datetime import timedelta
            return due_at + timedelta(minutes=int(minutes))
    return None


def delete_task(db: Session, task_id: int) -> None:
    task = get_task(db, task_id)
    _log(db, "task.deleted", task)
    db.delete(task)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def get_overdue_tasks(db: Session, now: datetime | None = None) -> list[Task]:
    now = _normalize_due(now) if now else datetime.now(timezone.utc)
    rows = get_tasks(db, include_completed=False)
    return [t for t in rows if t.due_at and _aware(t.due_at) < now and t.status not in {"completed", "cancelled"}]


def postpone_task(
    db: Session,
    task_id: int,
    *,
    new_due_at: datetime | None = None,
    new_start_at: datetime | None = None,
    reason: str | None = None,
) -> Task:
    """Explicitly postpone a task and record it for insights/replanning."""
    task = get_task(db, task_id)
    due = _normalize_due(new_due_at) if new_due_at is not None else task.due_at
    start = _normalize_due(new_start_at) if new_start_at is not None else task.start_at
    if start and due and start > due:
        raise ValueError("Task start time must be before or equal to the deadline.")
    task.due_at = due
    task.start_at = start
    task.postponed_count = int(task.postponed_count or 0) + 1
    task.last_postponed_at = utcnow()
    task.updated_at = utcnow()
    detail = f"Postponed '{task.title}' (count {task.postponed_count})"
    if reason:
        detail += f": {str(reason)[:200]}"
    _log(db, "task.postponed", task, detail)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(task)
    return task


def split_task(db: Session, task_id: int, subtasks: list[str]) -> list[Task]:
    if not subtasks or len(subtasks) > 20:
        raise ValueError("Provide 1-20 subtasks.")
    parent = get_task(db, task_id)
    created: list[Task] = []
    for name in subtasks:
        created.append(
            create_task(
                db,
                title=name,
                priority=parent.priority,
                parent_id=task_id,
                category=parent.category,
                due_at=parent.due_at,
                energy_level=parent.energy_level,
            )
        )
    return created
