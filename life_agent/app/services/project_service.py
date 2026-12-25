"""Project-level management: projects, milestones, progress and blocking tasks."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import ActivityLog, Milestone, Project, Task, utcnow

PROJECT_STATUSES = {"active", "on_hold", "completed", "cancelled"}
MILESTONE_STATUSES = {"pending", "completed"}


def _normalize_due(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("Datetime values must include a timezone.")
    return value.astimezone(timezone.utc)


def _log(db: Session, action: str, entity_type: str, entity_id: str | int, detail: str) -> None:
    db.add(ActivityLog(action=action, entity_type=entity_type, entity_id=str(entity_id), detail=detail[:500]))


def _validate_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise ValueError("Project name must be 1-200 characters.")
    return name


def _validate_status(value: str | None, allowed: set[str], label: str) -> str:
    status = (value or "active").strip().lower()
    if status not in allowed:
        raise ValueError(f"Invalid {label} status. Expected one of: {', '.join(sorted(allowed))}.")
    return status


def create_project(
    db: Session,
    name: str,
    description: str | None = None,
    due_at: datetime | None = None,
    status: str = "active",
) -> Project:
    row = Project(
        name=_validate_name(name),
        description=(description.strip() if isinstance(description, str) and description.strip() else None),
        due_at=_normalize_due(due_at),
        status=_validate_status(status, PROJECT_STATUSES, "project"),
    )
    db.add(row)
    try:
        db.flush()
        _log(db, "project.created", "project", row.id, row.name)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return row


def get_project(db: Session, project_id: int) -> Project:
    row = db.get(Project, project_id)
    if row is None:
        raise ValueError("Project not found.")
    return row


def get_projects(db: Session, status: str | None = None, include_completed: bool = False) -> list[Project]:
    query = select(Project).order_by(Project.due_at.is_(None), Project.due_at, Project.name)
    if status:
        query = query.where(Project.status == _validate_status(status, PROJECT_STATUSES, "project"))
    elif not include_completed:
        query = query.where(Project.status.notin_(["completed", "cancelled"]))
    return list(db.scalars(query).all())


def update_project(db: Session, project_id: int, **changes) -> Project:
    row = get_project(db, project_id)
    allowed = {"name", "description", "due_at", "status"}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"Cannot update: {', '.join(sorted(unknown))}.")
    if "name" in changes and changes["name"] is not None:
        row.name = _validate_name(changes["name"])
    if "description" in changes:
        desc = changes["description"]
        row.description = desc.strip() if isinstance(desc, str) and desc.strip() else None
    if "due_at" in changes:
        row.due_at = _normalize_due(changes["due_at"])
    if "status" in changes and changes["status"] is not None:
        row.status = _validate_status(changes["status"], PROJECT_STATUSES, "project")
    row.updated_at = utcnow()
    _log(db, "project.updated", "project", row.id, row.name)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return row


def delete_project(db: Session, project_id: int) -> None:
    row = get_project(db, project_id)
    # Explicitly unassign tasks so SQLite foreign keys with ON DELETE SET NULL behave consistently.
    for task in db.scalars(select(Task).where(Task.project_id == project_id)).all():
        task.project_id = None
    for milestone in db.scalars(select(Milestone).where(Milestone.project_id == project_id)).all():
        db.delete(milestone)
    _log(db, "project.deleted", "project", row.id, row.name)
    db.delete(row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def create_milestone(
    db: Session,
    project_id: int,
    title: str,
    due_at: datetime | None = None,
    status: str = "pending",
) -> Milestone:
    get_project(db, project_id)
    title = (title or "").strip()
    if not title or len(title) > 240:
        raise ValueError("Milestone title must be 1-240 characters.")
    row = Milestone(
        project_id=project_id,
        title=title,
        due_at=_normalize_due(due_at),
        status=_validate_status(status, MILESTONE_STATUSES, "milestone"),
        completed_at=utcnow() if status == "completed" else None,
    )
    db.add(row)
    try:
        db.flush()
        _log(db, "milestone.created", "milestone", row.id, row.title)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return row


def get_milestones(db: Session, project_id: int | None = None) -> list[Milestone]:
    query = select(Milestone).order_by(Milestone.due_at.is_(None), Milestone.due_at, Milestone.title)
    if project_id is not None:
        query = query.where(Milestone.project_id == project_id)
    return list(db.scalars(query).all())


def complete_milestone(db: Session, milestone_id: int, completed: bool = True) -> Milestone:
    row = db.get(Milestone, milestone_id)
    if row is None:
        raise ValueError("Milestone not found.")
    row.status = "completed" if completed else "pending"
    row.completed_at = utcnow() if completed else None
    _log(db, "milestone.updated", "milestone", row.id, f"{row.title}: {row.status}")
    db.commit()
    db.refresh(row)
    return row


def delete_milestone(db: Session, milestone_id: int) -> None:
    row = db.get(Milestone, milestone_id)
    if row is None:
        raise ValueError("Milestone not found.")
    _log(db, "milestone.deleted", "milestone", row.id, row.title)
    db.delete(row)
    db.commit()


def _milestone_dict(row: Milestone) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "title": row.title,
        "due_at": row.due_at.isoformat() if row.due_at else None,
        "status": row.status,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
    }


def project_summary(db: Session, project_id: int, now: datetime | None = None) -> dict[str, Any]:
    """Deterministic project summary, including tasks that block project progress."""
    project = get_project(db, project_id)
    now = now or datetime.now(timezone.utc)
    tasks = list(db.scalars(select(Task).where(Task.project_id == project_id).order_by(Task.due_at.is_(None), Task.due_at)).all())
    milestones = get_milestones(db, project_id)
    all_tasks = list(db.scalars(select(Task)).all())
    by_id = {t.id: t for t in all_tasks}
    active = [t for t in tasks if t.status not in {"completed", "cancelled"}]
    completed = [t for t in tasks if t.status == "completed"]
    blocked = [t for t in active if t.status == "blocked" or (t.depends_on_task_id and (by_id.get(t.depends_on_task_id) is None or by_id[t.depends_on_task_id].status != "completed"))]

    # Tasks that other active tasks depend on; these gate progress.
    dependents: dict[int, list[Task]] = {}
    for candidate in all_tasks:
        if candidate.depends_on_task_id and candidate.status not in {"completed", "cancelled"}:
            dependents.setdefault(candidate.depends_on_task_id, []).append(candidate)
    blocking = []
    for task in active:
        blocked_by = dependents.get(task.id, [])
        if blocked_by:
            blocking.append({
                "task_id": task.id,
                "title": task.title,
                "status": task.status,
                "blocks": [{"id": d.id, "title": d.title, "status": d.status} for d in blocked_by],
                "reason": f"'{task.title}' must be completed before " + ", ".join(f"'{d.title}'" for d in blocked_by) + " can progress.",
            })
    external_prereqs = []
    project_ids = {t.id for t in tasks}
    for task in active:
        dep_id = task.depends_on_task_id
        if dep_id is None:
            continue
        dep = by_id.get(dep_id)
        if dep is None or dep.status != "completed":
            external_prereqs.append({
                "task_id": task.id,
                "title": task.title,
                "depends_on_task_id": dep_id,
                "prerequisite_title": dep.title if dep else "(missing task)",
                "prerequisite_status": dep.status if dep else "missing",
                "is_within_project": dep_id in project_ids,
                "reason": f"'{task.title}' is waiting on '{dep.title if dep else 'a missing task'}'.",
            })

    progress = round(sum(int(t.progress or 0) for t in tasks) / len(tasks)) if tasks else 0
    completion = round(len(completed) / len(tasks) * 100) if tasks else 0
    overdue = [t for t in active if t.due_at and t.due_at < now]
    summary = {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "due_at": project.due_at.isoformat() if project.due_at else None,
        "status": project.status,
        "is_overdue": bool(project.due_at and project.due_at < now and project.status not in {"completed", "cancelled"}),
        "task_count": len(tasks),
        "completed_tasks": len(completed),
        "active_tasks": len(active),
        "blocked_tasks": [{"id": t.id, "title": t.title, "status": t.status} for t in blocked],
        "overdue_tasks": [{"id": t.id, "title": t.title, "due_at": t.due_at.isoformat() if t.due_at else None} for t in overdue],
        "progress_percent": progress,  # mean of per-task progress (confirmed user/service updates)
        "completion_percent": completion,  # completed / total tasks
        "milestones": [_milestone_dict(m) for m in milestones],
        "milestones_completed": sum(1 for m in milestones if m.status == "completed"),
        "blocking_tasks": blocking,
        "external_prerequisites": external_prereqs,
        "tasks": [{
            "id": t.id, "title": t.title, "status": t.status, "priority": t.priority,
            "progress": t.progress, "due_at": t.due_at.isoformat() if t.due_at else None,
            "estimated_minutes": t.estimated_minutes, "actual_minutes": t.actual_minutes,
            "depends_on_task_id": t.depends_on_task_id,
        } for t in tasks],
        "progress_basis": "progress_percent = mean(task.progress); completion_percent = completed / total tasks. Not a productivity score.",
    }
    return summary


def list_project_summaries(db: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    return [project_summary(db, p.id, now=now) for p in get_projects(db, include_completed=True)]
