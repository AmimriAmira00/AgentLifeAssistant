"""Phase 3 API: time blocking, adaptive replanning, working preferences, projects, habits, insights."""

from __future__ import annotations

from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.schemas import (
    HabitCompleteRequest, HabitCreate, HabitUpdate, MilestoneCreate, MilestoneUpdate,
    ProjectCreate, ProjectUpdate, ReplanRequest, TaskPostpone,
    TimeBlockRequest, WorkPreferencesUpdate,
)
from app.database.database import get_db
from app.services import (
    adaptive_scheduling_service, habit_service, project_service,
    productivity_insights_service, task_service, time_blocking_service,
    work_preferences_service,
)

router = APIRouter(prefix="/api", tags=["productivity"])


def _bad(exc: ValueError):
    raise HTTPException(400, str(exc)) from exc


def _day(value: str | None) -> date:
    try:
        return date.fromisoformat(value) if value else date.today()
    except ValueError as exc:
        raise HTTPException(400, "day must be YYYY-MM-DD") from exc


# --- Working preferences ---

@router.get("/work-preferences")
def get_work_preferences(db: Session = Depends(get_db)):
    return work_preferences_service.get_work_preferences(db)


@router.put("/work-preferences")
def update_work_preferences(data: WorkPreferencesUpdate, db: Session = Depends(get_db)):
    payload = {k: v for k, v in data.model_dump().items() if v is not None}
    try:
        return work_preferences_service.update_work_preferences(db, **payload)
    except ValueError as exc:
        _bad(exc)


@router.get("/work-preferences/windows")
def work_windows(day: str | None = None, days: int = 1, db: Session = Depends(get_db)):
    from datetime import timedelta
    start = _day(day)
    out = []
    for i in range(max(1, min(days, 7))):
        win = work_preferences_service.windows_for_day(db, start + timedelta(days=i))
        out.append({
            "day": win["day"], "is_workday": win["is_workday"], "timezone": win["timezone"],
            "work_window": [d.isoformat() for d in win["work_window"]] if win["work_window"] else None,
            "study_window": [d.isoformat() for d in win["study_window"]] if win["study_window"] else None,
            "peak_window": [d.isoformat() for d in win["peak_window"]] if win["peak_window"] else None,
            "activity_days": win["activity_days"],
        })
    return out


# --- Time blocking ---

@router.post("/time-blocks")
def time_blocks(data: TimeBlockRequest, db: Session = Depends(get_db)):
    try:
        return time_blocking_service.build_time_blocks(
            db, _day(data.start_day), days=data.days,
            task_ids=data.task_ids, project_id=data.project_id,
            include_habits=data.include_habits,
        )
    except ValueError as exc:
        _bad(exc)


# --- Adaptive replanning (always requires approval before writes) ---

@router.get("/replans/changes")
def detect_replan_changes(day: str | None = None, horizon_days: int = 1, db: Session = Depends(get_db)):
    return {"changes": adaptive_scheduling_service.detect_changes(db, _day(day), horizon_days=max(1, min(horizon_days, 7)))}


@router.post("/replans/propose", status_code=201)
def propose_replan(data: ReplanRequest, db: Session = Depends(get_db)):
    try:
        return adaptive_scheduling_service.propose_replan(
            db, _day(data.day), horizon_days=data.horizon_days,
            trigger=data.trigger, auto_detect=data.auto_detect,
            affected_task_ids=data.affected_task_ids,
            affected_event_ids=data.affected_event_ids,
        )
    except ValueError as exc:
        _bad(exc)


@router.get("/replans")
def list_replans(status: str | None = None, limit: int = 50, db: Session = Depends(get_db)):
    return adaptive_scheduling_service.list_proposals(db, status=status, limit=limit)


@router.get("/replans/{proposal_id}")
def get_replan(proposal_id: int, db: Session = Depends(get_db)):
    try:
        return adaptive_scheduling_service.load_proposal(db, proposal_id)
    except ValueError as exc:
        _bad(exc)


@router.post("/replans/{proposal_id}/approve")
def approve_replan(proposal_id: int, db: Session = Depends(get_db)):
    try:
        result = adaptive_scheduling_service.approve_replan(db, proposal_id)
        return {
            "proposal_id": result["proposal_id"], "status": result["status"],
            "saved_count": len(result["created"]),
            "created_event_ids": [e.id for e in result["created"]],
            "removed_event_ids": result["removed_event_ids"],
        }
    except ValueError as exc:
        _bad(exc)


@router.post("/replans/{proposal_id}/reject")
def reject_replan(proposal_id: int, db: Session = Depends(get_db)):
    try:
        return adaptive_scheduling_service.reject_replan(db, proposal_id)
    except ValueError as exc:
        _bad(exc)


# --- Projects & milestones ---

@router.get("/projects")
def list_projects(include_completed: bool = True, db: Session = Depends(get_db)):
    return project_service.list_project_summaries(db)


@router.post("/projects", status_code=201)
def create_project(data: ProjectCreate, db: Session = Depends(get_db)):
    try:
        row = project_service.create_project(db, **data.model_dump())
        return project_service.project_summary(db, row.id)
    except ValueError as exc:
        _bad(exc)


@router.get("/projects/{project_id}")
def get_project(project_id: int, db: Session = Depends(get_db)):
    try:
        return project_service.project_summary(db, project_id)
    except ValueError as exc:
        _bad(exc)


@router.patch("/projects/{project_id}")
def update_project(project_id: int, data: ProjectUpdate, db: Session = Depends(get_db)):
    try:
        project_service.update_project(db, project_id, **data.model_dump(exclude_none=True))
        return project_service.project_summary(db, project_id)
    except ValueError as exc:
        _bad(exc)


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, db: Session = Depends(get_db)):
    try:
        project_service.delete_project(db, project_id)
        return {"ok": True}
    except ValueError as exc:
        _bad(exc)


@router.post("/milestones", status_code=201)
def create_milestone(data: MilestoneCreate, db: Session = Depends(get_db)):
    try:
        row = project_service.create_milestone(db, **data.model_dump())
        return {"id": row.id, "project_id": row.project_id, "title": row.title,
                "due_at": row.due_at.isoformat() if row.due_at else None, "status": row.status}
    except ValueError as exc:
        _bad(exc)


@router.patch("/milestones/{milestone_id}")
def update_milestone(milestone_id: int, data: MilestoneUpdate, db: Session = Depends(get_db)):
    try:
        row = project_service.complete_milestone(db, milestone_id, completed=data.completed)
        return {"id": row.id, "project_id": row.project_id, "title": row.title, "status": row.status}
    except ValueError as exc:
        _bad(exc)


@router.delete("/milestones/{milestone_id}")
def delete_milestone(milestone_id: int, db: Session = Depends(get_db)):
    try:
        project_service.delete_milestone(db, milestone_id)
        return {"ok": True}
    except ValueError as exc:
        _bad(exc)


# --- Habits & routines ---

@router.get("/habits")
def list_habits(active_only: bool = False, db: Session = Depends(get_db)):
    rows = habit_service.get_habits(db, active_only=active_only)
    statuses = {s["habit_id"]: s for s in habit_service.habit_summary(db)["habits"]}
    return [{**{k: getattr(r, k) for k in ("id", "name", "description", "schedule_type", "schedule_days", "time_of_day", "duration_minutes", "category", "is_active", "show_on_calendar", "reminder_enabled")}, "streak": statuses.get(r.id, {}).get("streak", 0), "consistency_percent": statuses.get(r.id, {}).get("consistency_percent", 0)} for r in rows]


@router.post("/habits", status_code=201)
def create_habit(data: HabitCreate, db: Session = Depends(get_db)):
    try:
        r = habit_service.create_habit(db, **data.model_dump())
        return {"id": r.id, "name": r.name, "schedule_type": r.schedule_type}
    except ValueError as exc:
        _bad(exc)


@router.patch("/habits/{habit_id}")
def update_habit(habit_id: int, data: HabitUpdate, db: Session = Depends(get_db)):
    try:
        r = habit_service.update_habit(db, habit_id, **data.model_dump(exclude_none=True))
        return {"id": r.id, "name": r.name, "schedule_type": r.schedule_type}
    except ValueError as exc:
        _bad(exc)


@router.delete("/habits/{habit_id}")
def delete_habit(habit_id: int, db: Session = Depends(get_db)):
    try:
        habit_service.delete_habit(db, habit_id)
        return {"ok": True}
    except ValueError as exc:
        _bad(exc)


@router.post("/habits/{habit_id}/complete")
def complete_habit(habit_id: int, data: HabitCompleteRequest | None = None, db: Session = Depends(get_db)):
    try:
        payload = (data or HabitCompleteRequest()).model_dump()
        return habit_service.complete_habit(db, habit_id, on_date=payload.get("on_date"), note=payload.get("note"))
    except ValueError as exc:
        _bad(exc)


@router.post("/habits/{habit_id}/undo")
def undo_habit(habit_id: int, on_date: str | None = None, db: Session = Depends(get_db)):
    try:
        return habit_service.undo_completion(db, habit_id, on_date=on_date)
    except ValueError as exc:
        _bad(exc)


@router.get("/habits/summary")
def habit_summary(day: str | None = None, lookback: int = 60, db: Session = Depends(get_db)):
    return habit_service.habit_summary(db, on_date=_day(day), lookback=lookback)


@router.get("/habits/occurrences")
def habit_occurrences(day: str | None = None, days: int = 7, db: Session = Depends(get_db)):
    return habit_service.occurrences_for_range(db, _day(day), days=max(1, min(days, 30)))


# --- Insights ---

@router.get("/insights")
def insights(week_start: str | None = None, weeks: int = 4, db: Session = Depends(get_db)):
    return productivity_insights_service.generate_insights(db, week_start=week_start, weeks=weeks)


# --- Explicit postponement ---

@router.post("/tasks/{task_id}/postpone")
def postpone_task(task_id: int, data: TaskPostpone, db: Session = Depends(get_db)):
    try:
        task = task_service.postpone_task(
            db, task_id, new_due_at=data.new_due_at,
            new_start_at=data.new_start_at, reason=data.reason,
        )
        return {
            "id": task.id, "title": task.title,
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "postponed_count": int(task.postponed_count or 0),
            "last_postponed_at": task.last_postponed_at.isoformat() if task.last_postponed_at else None,
        }
    except ValueError as exc:
        _bad(exc)
