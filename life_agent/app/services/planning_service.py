"""Daily planning: deterministic, approval-gated plan proposals.

The planner never writes to the DB. apply/approve functions perform explicit writes.
Phase 3 delegates slot selection to the preference-aware time-blocking engine.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import CalendarEvent, PlanAppliedEdit, Task
from app.services import time_blocking_service as tbs, work_preferences_service as wps
from app.services.calendar_service import check_conflicts, create_event, find_conflicts, get_events
from app.services.task_service import get_overdue_tasks, get_tasks

FOCUS_DESCRIPTION = tbs.FOCUS_DESCRIPTION
MAX_DURATION = tbs.MAX_DURATION
WORK_START = tbs.WORK_START
WORK_END = tbs.WORK_END
LUNCH_START = tbs.LUNCH_START
LUNCH_END = tbs.LUNCH_END
BREAK_MINUTES = 15


def _zone() -> ZoneInfo:
    return wps._zone()


def _local(value: datetime) -> datetime:
    return tbs._local(value)


def _duration_for(task: Task) -> timedelta:
    return tbs._duration_for(task)


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and a_end > b_start


def _busy_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    return tbs._busy_intervals(intervals)


def _add_break(interval: tuple[datetime, datetime]) -> list[tuple[datetime, datetime]]:
    start, end = interval
    return [(start, end), (end, end + timedelta(minutes=BREAK_MINUTES))]


def _find_slot(cursor: datetime, finish: datetime, busy: list[tuple[datetime, datetime]], duration: timedelta) -> datetime | None:
    cursor = cursor.replace(second=0, microsecond=0)
    remainder = cursor.minute % 15
    if remainder:
        cursor = cursor + timedelta(minutes=(15 - remainder))
    while cursor + duration <= finish:
        candidate_end = cursor + duration
        overlap = next(((a, b) for a, b in busy if _overlaps(cursor, candidate_end, a, b)), None)
        if overlap:
            cursor = overlap[1]
            remainder = cursor.minute % 15
            if remainder:
                cursor = cursor + timedelta(minutes=(15 - remainder))
            continue
        lunch_start = cursor.replace(hour=LUNCH_START.hour, minute=LUNCH_START.minute, second=0, microsecond=0)
        lunch_end = cursor.replace(hour=LUNCH_END.hour, minute=LUNCH_END.minute, second=0, microsecond=0)
        if _overlaps(cursor, candidate_end, lunch_start, lunch_end):
            cursor = lunch_end
            continue
        return cursor
    return None


def _task_sort_key(task: Task):
    priority_rank = {"urgent": 0, "high": 1, "medium": 2, "low": 3}.get(task.priority, 4)
    due = task.due_at or datetime.max.replace(tzinfo=timezone.utc)
    return (priority_rank, due, -(task.estimated_minutes or 60))


def _eligible_tasks(tasks: list[Task]) -> tuple[list[Task], list[dict]]:
    active = [t for t in tasks if t.status in {"pending", "in_progress", "blocked"}]
    by_id = {t.id: t for t in tasks}
    blocked = []
    eligible = []
    for task in active:
        if task.depends_on_task_id:
            dep = by_id.get(task.depends_on_task_id)
            if dep is None or dep.status != "completed":
                blocked.append({
                    "id": task.id,
                    "title": task.title,
                    "reason": f"Blocked by dependency task #{task.depends_on_task_id} not completed.",
                    "depends_on_task_id": task.depends_on_task_id,
                })
                continue
        eligible.append(task)
    eligible.sort(key=_task_sort_key)
    return eligible, blocked


def _event_to_dict(event: CalendarEvent) -> dict:
    return {
        "id": event.id,
        "title": event.title,
        "start": event.start_at.isoformat(),
        "end": event.end_at.isoformat(),
        "location": event.location,
        "source": event.source,
        "is_flexible": bool(event.is_flexible),
        "is_read_only": event.source != "local",
    }


def _collect_conflicts(events: list[CalendarEvent]) -> list[dict]:
    return tbs._collect_conflicts(events)


def _deadline_issues(tasks: list[Task], day_end: datetime) -> list[dict]:
    issues = []
    for task in tasks:
        if not task.due_at or task.status in {"completed", "cancelled"}:
            continue
        due_local = _local(task.due_at)
        if due_local < day_end and task.status != "completed":
            issues.append({
                "task_id": task.id,
                "title": task.title,
                "due_at": task.due_at.isoformat(),
                "message": f"'{task.title}' is due before the end of this planning window and is not completed.",
            })
    return issues


def _missing_info(tasks: list[Task]) -> list[str]:
    out = []
    for task in tasks:
        if task.estimated_minutes is None and task.status in {"pending", "in_progress"}:
            out.append(f"'{task.title}' has no estimated duration (defaulting to 60 minutes for planning).")
    seen = set(); deduped = []
    for item in out:
        if item not in seen:
            seen.add(item); deduped.append(item)
    return deduped[:6]


def _fit_score(task: Task, slot_start: datetime) -> int:
    hour = slot_start.hour
    if task.energy_level == "high":
        return -abs(hour - 9)
    if task.energy_level == "low":
        return -abs(hour - 15)
    return -abs(hour - 11)


def _propose_movable_edits(
    db: Session,
    events: list[CalendarEvent],
    suggestions: list[dict],
    day_start: datetime,
    day_end: datetime,
    break_minutes: int,
) -> list[dict]:
    """Propose moving flexible local events only when they block a suggested focus block."""
    movable = [e for e in events if e.is_flexible and e.source == "local" and e.description != FOCUS_DESCRIPTION]
    fixed_busy = [(_local(e.start_at), _local(e.end_at)) for e in events if (not e.is_flexible or e.source != "local" or e.description == FOCUS_DESCRIPTION)]
    movable_busy = {e.id: (_local(e.start_at), _local(e.end_at)) for e in movable}
    busy = _busy_intervals(fixed_busy + list(movable_busy.values()))
    proposed_edits: list[dict] = []
    moved_ids: set[int] = set()

    for item in suggestions:
        required_start = _local(datetime.fromisoformat(item["start"]))
        duration = _local(datetime.fromisoformat(item["end"])) - required_start
        # If a flexible event occupies the proposed focus slot, propose relocating the event.
        for event in sorted(movable, key=lambda e: _local(e.start_at)):
            if event.id in moved_ids or event.id not in movable_busy:
                continue
            e_start, e_end = movable_busy[event.id]
            if not _overlaps(required_start, required_start + duration, e_start, e_end):
                continue
            busy_without = _busy_intervals(fixed_busy + [v for k, v in movable_busy.items() if k != event.id])
            anchor = max(e_end, required_start + duration + timedelta(minutes=break_minutes))
            new_start = _find_slot(anchor, day_end, _busy_intervals(busy_without + [(required_start, required_start + duration)]), e_end - e_start)
            if new_start is None:
                new_start = _find_slot(day_start, day_end, _busy_intervals(busy_without + [(required_start, required_start + duration)]), e_end - e_start)
            if new_start is None:
                continue
            new_end = new_start + (e_end - e_start)
            if find_conflicts(db, new_start, new_end, exclude_id=event.id):
                continue
            proposed_edits.append({
                "event_id": event.id,
                "title": event.title,
                "original_start": event.start_at.isoformat(),
                "original_end": event.end_at.isoformat(),
                "new_start": new_start.astimezone(timezone.utc).isoformat(),
                "new_end": new_end.astimezone(timezone.utc).isoformat(),
                "reason": "Made room for a priority/deadline-driven focus block.",
            })
            moved_ids.add(event.id)
            movable_busy[event.id] = (new_start, new_end)
            busy[:] = _busy_intervals(fixed_busy + list(movable_busy.values()))
    return proposed_edits


def daily_plan(db: Session, day: date | None = None) -> dict:
    day = day or datetime.now(_zone()).date()
    win = wps.windows_for_day(db, day)
    prefs = win["preferences"]
    work = win["work_window"] or (
        datetime.combine(day, _hhmm(prefs["work_start"]), tzinfo=_zone()),
        datetime.combine(day, _hhmm(prefs["work_end"]), tzinfo=_zone()),
    )
    day_start, day_end = work
    now_local = datetime.now(_zone())

    events = get_events(db, day_start, day_end)
    conflicts = _collect_conflicts(events)
    tasks = get_tasks(db, include_completed=True)
    overdue = get_overdue_tasks(db)
    eligible, blocked = _eligible_tasks(tasks)
    missing = _missing_info(eligible)
    deadline_issues = _deadline_issues(tasks, day_end)

    result = tbs.build_time_blocks(db, day, days=1, include_habits=True, now=now_local)
    suggestions = result["blocks"]
    unscheduled = result["unscheduled_tasks"]
    breaks = result["breaks"]
    proposed_edits = _propose_movable_edits(db, events, suggestions, day_start, day_end, int(prefs["break_duration_minutes"]))

    explanation_parts = []
    if conflicts:
        explanation_parts.append(f"Detected {len(conflicts)} existing calendar conflict(s); resolve them before relying on this plan.")
    if overdue:
        explanation_parts.append(f"{len(overdue)} overdue task(s) were prioritized.")
    if blocked:
        explanation_parts.append(f"{len(blocked)} task(s) are blocked by incomplete dependencies.")
    if unscheduled:
        explanation_parts.append(f"{len(unscheduled)} task(s) did not fit; reduce scope, extend hours, or pick another day.")
    explanation_parts.append(result["explanation"])
    if missing:
        explanation_parts.append("Some tasks are missing estimates; 60-minute defaults were used.")

    return {
        "day": day.isoformat(),
        "timezone": settings.timezone,
        "work_hours": {
            "start": day_start.isoformat(),
            "end": day_end.isoformat(),
            "lunch_start": "12:30",
            "lunch_end": "13:30",
            "is_workday": win["is_workday"],
            "peak_start": win["peak_window"][0].isoformat() if win["peak_window"] else None,
            "peak_end": win["peak_window"][1].isoformat() if win["peak_window"] else None,
            "preferences_used": prefs,
        },
        "events": [_event_to_dict(event) for event in events],
        "conflicts": conflicts,
        "deadline_issues": deadline_issues,
        "missing_information": missing,
        "blocked_tasks": blocked,
        "breaks": breaks,
        "habit_occurrences": result["habit_occurrences"],
        "approaching_deadlines": [
            {
                "id": task.id,
                "title": task.title,
                "due_at": task.due_at.isoformat(),
                "priority": task.priority,
                "estimated_minutes": task.estimated_minutes,
            }
            for task in sorted(
                [t for t in tasks if t.due_at and t.status not in {"completed", "cancelled"}],
                key=lambda t: t.due_at,
            )[:5]
        ],
        "suggested_tasks": suggestions,
        "unscheduled_tasks": unscheduled,
        "proposed_edits": proposed_edits,
        "explanation": " ".join(explanation_parts),
    }


def _hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def _already_saved_for_day(db: Session, day: date) -> set[str]:
    day_start = datetime.combine(day, time.min, tzinfo=_zone())
    day_end = day_start + timedelta(days=1)
    rows = db.scalars(select(CalendarEvent).where(CalendarEvent.start_at >= day_start, CalendarEvent.start_at < day_end)).all()
    return {event.title for event in rows if event.description == FOCUS_DESCRIPTION}


def _already_applied_edit_ids(db: Session, day: date) -> set[int]:
    return {row.event_id for row in db.query(PlanAppliedEdit).filter(PlanAppliedEdit.day == day.isoformat()).all()}


def approve_daily_plan(db: Session, day: date | None = None) -> list[CalendarEvent]:
    result = apply_plan_changes(db, day, accepted_edit_ids=[], include_focus_blocks=True)
    return result["created"]


def apply_plan_changes(
    db: Session,
    day: date | None = None,
    accepted_edit_ids: list[int] | None = None,
    include_focus_blocks: bool = True,
) -> dict:
    """Apply accepted event moves and/or focus blocks atomically."""
    proposal = daily_plan(db, day)
    target_day = date.fromisoformat(proposal["day"])
    accepted = set(accepted_edit_ids or [])
    proposed_by_id = {edit["event_id"]: edit for edit in proposal["proposed_edits"]}
    already_applied = _already_applied_edit_ids(db, target_day)
    unknown = accepted - set(proposed_by_id) - already_applied
    if unknown:
        raise ValueError(f"Unknown or expired proposed edit ids: {sorted(unknown)}")

    pending_edits = [proposed_by_id[event_id] for event_id in accepted if event_id in proposed_by_id and event_id not in already_applied]

    created: list[CalendarEvent] = []
    applied_edits: list[dict] = []
    try:
        for edit in pending_edits:
            event = db.get(CalendarEvent, edit["event_id"])
            if event is None:
                raise ValueError("A proposed event no longer exists.")
            if event.source == "google" or not event.is_flexible:
                raise ValueError("Only flexible local events can be moved by the planner.")
            original_start = event.start_at
            original_end = event.end_at
            new_start = datetime.fromisoformat(edit["new_start"])
            new_end = datetime.fromisoformat(edit["new_end"])
            if new_end <= new_start:
                raise ValueError("Invalid proposed event time range.")
            conflicts = check_conflicts(db, new_start, new_end, exclude_id=event.id)
            if conflicts:
                raise ValueError("A proposed move now conflicts with the calendar; re-generate the plan.")
            event.start_at = new_start
            event.end_at = new_end
            event.is_dirty = True
            db.add(event)
            db.add(PlanAppliedEdit(
                day=target_day.isoformat(),
                event_id=event.id,
                original_start=original_start,
                original_end=original_end,
                new_start=new_start,
                new_end=new_end,
            ))
            applied_edits.append(edit)

        existing_titles = _already_saved_for_day(db, target_day)
        if include_focus_blocks:
            for item in proposal["suggested_tasks"]:
                title = f"Focus: {item['title']}"
                if title in existing_titles:
                    continue
                start_at = datetime.fromisoformat(item["start"])
                end_at = datetime.fromisoformat(item["end"])
                conflicts = check_conflicts(db, start_at, end_at)
                if conflicts:
                    raise ValueError("Focus block conflicts with calendar; re-generate the plan.")
                event = create_event(db, title=title, start_at=start_at, end_at=end_at, description=FOCUS_DESCRIPTION)
                created.append(event)
                existing_titles.add(title)

        db.commit()
    except Exception:
        db.rollback()
        raise

    for event in created:
        db.refresh(event)
    return {"created": created, "edits_applied": applied_edits, "warnings": proposal.get("conflicts", [])}
