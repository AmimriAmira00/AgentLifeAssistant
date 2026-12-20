"""Daily planning: propose focus blocks and optional moves of flexible local events."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import CalendarEvent, PlanAppliedEdit
from app.services.calendar_service import check_conflicts, create_event, get_events, update_event
from app.services.task_service import get_tasks

FOCUS_DESCRIPTION = "Approved block from the daily plan."
BREAK = timedelta(minutes=15)
DURATION = timedelta(minutes=60)


def _local(value: datetime) -> datetime:
    zone = ZoneInfo(settings.timezone)
    return value.replace(tzinfo=timezone.utc).astimezone(zone) if value.tzinfo is None else value.astimezone(zone)


def _find_slot(cursor: datetime, finish: datetime, busy: list[tuple[datetime, datetime]]) -> datetime | None:
    while cursor + DURATION <= finish:
        overlap = next(((a, b) for a, b in busy if cursor < b and cursor + DURATION > a), None)
        if overlap:
            cursor = overlap[1]
            continue
        return cursor
    return None


def daily_plan(db: Session, day: date | None = None, work_start: time = time(9), work_end: time = time(17)) -> dict:
    """Build a read-only proposal. Nothing is written to the calendar here."""
    day = day or datetime.now().astimezone().date()
    zone = ZoneInfo(settings.timezone)
    day_start = datetime.combine(day, time.min, tzinfo=zone)
    day_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    events = get_events(db, day_start, day_end)
    tasks = get_tasks(db)

    already_planned = {
        event.title.removeprefix("Focus: ")
        for event in events if event.description == FOCUS_DESCRIPTION
    }
    tasks = [task for task in tasks if task.title not in already_planned]
    due_soon = [
        task for task in tasks
        if task.due_at and _local(task.due_at).date() <= day + timedelta(days=2)
    ]

    fixed_events = [
        event for event in events
        if event.source != "local" or not event.is_flexible or event.description == FOCUS_DESCRIPTION
    ]
    flexible_events = sorted(
        [
            event for event in events
            if event.source == "local" and event.is_flexible and event.description != FOCUS_DESCRIPTION
        ],
        key=lambda event: event.start_at,
    )
    fixed_busy = sorted(((_local(e.start_at), _local(e.end_at)) for e in fixed_events), key=lambda item: item[0])
    movable = [(_local(e.start_at), _local(e.end_at)) for e in flexible_events]
    busy = fixed_busy + movable

    cursor = datetime.combine(day, work_start, tzinfo=zone)
    finish = datetime.combine(day, work_end, tzinfo=zone)
    slots: list[dict] = []
    edits: list[dict] = []
    moved: set[int] = set()

    ordered = sorted(
        tasks,
        key=lambda task: (
            task.priority not in ("urgent", "high"),
            _local(task.due_at) if task.due_at else datetime.max.replace(tzinfo=timezone.utc),
        ),
    )
    for task in ordered:
        found = _find_slot(cursor, finish, busy)
        if found is not None:
            slots.append(_slot(task, found))
            cursor = found + DURATION + BREAK
            continue

        candidate = next((e for e in flexible_events if e.id not in moved), None)
        if candidate is None:
            continue
        old_start, old_end = _local(candidate.start_at), _local(candidate.end_at)
        if old_start < cursor or old_start + DURATION > finish:
            continue
        new_start = finish + BREAK
        new_end = new_start + (old_end - old_start)
        others = fixed_busy + [
            interval for event, interval in zip(flexible_events, movable) if event.id != candidate.id
        ]
        if any(new_start < end and new_end > start for start, end in others):
            continue
        slots.append(_slot(task, old_start))
        edits.append({
            "event_id": candidate.id,
            "title": candidate.title,
            "original_start": candidate.start_at.isoformat(),
            "original_end": candidate.end_at.isoformat(),
            "new_start": new_start.isoformat(),
            "new_end": new_end.isoformat(),
            "reason": f"Made room for the high-priority task: {task.title}",
        })
        moved.add(candidate.id)
        movable = [interval for event, interval in zip(flexible_events, movable) if event.id != candidate.id]
        movable.append((new_start, new_end))
        busy = fixed_busy + movable
        cursor = old_start + DURATION + BREAK

    return {
        "date": day.isoformat(),
        "events": events,
        "suggested_tasks": slots,
        "proposed_edits": edits,
        "unscheduled_tasks": [t for t in ordered if t.id not in {slot["task_id"] for slot in slots}],
        "approaching_deadlines": due_soon,
        "explanation": (
            "Urgent and high-priority tasks are placed first, then earlier deadlines. Existing "
            "events are treated as unavailable time; some flexible local events may be proposed "
            "for a later time. Nothing changes until you approve the blocks and/or the edits."
        ),
    }


def _slot(task, start: datetime) -> dict:
    return {
        "task_id": task.id,
        "title": task.title,
        "start": start.isoformat(),
        "end": (start + DURATION).isoformat(),
        "priority": task.priority,
    }


def apply_plan_changes(db: Session, day: date | None = None, accepted_edit_ids: list[int] | None = None, include_focus_blocks: bool = True) -> dict:
    """Apply approved edits and focus blocks together; roll everything back on failure."""
    proposal = daily_plan(db, day)
    accepted = set(accepted_edit_ids or [])
    proposed_ids = {edit["event_id"] for edit in proposal.get("proposed_edits", [])}
    applied_before = {
        row.event_id for row in db.scalars(
            select(PlanAppliedEdit).where(PlanAppliedEdit.day == proposal["date"])
        ).all()
    }
    unknown = accepted - proposed_ids - applied_before
    if unknown:
        raise ValueError(f"Unknown or expired proposed edit ids: {sorted(unknown)}")
    edits = [
        edit for edit in proposal.get("proposed_edits", [])
        if edit["event_id"] in accepted and edit["event_id"] not in applied_before
    ]
    created: list[CalendarEvent] = []
    try:
        for edit in edits:
            update_event(
                db, edit["event_id"], commit=False,
                start_at=datetime.fromisoformat(edit["new_start"]),
                end_at=datetime.fromisoformat(edit["new_end"]),
            )
            db.add(PlanAppliedEdit(
                day=proposal["date"],
                event_id=edit["event_id"],
                original_start=datetime.fromisoformat(edit["original_start"]),
                original_end=datetime.fromisoformat(edit["original_end"]),
                new_start=datetime.fromisoformat(edit["new_start"]),
                new_end=datetime.fromisoformat(edit["new_end"]),
            ))
        if include_focus_blocks:
            for slot in proposal["suggested_tasks"]:
                start = datetime.fromisoformat(slot["start"])
                end = datetime.fromisoformat(slot["end"])
                if check_conflicts(db, start, end):
                    raise ValueError(f"A calendar conflict appeared for {slot['title']}; nothing was saved.")
                created.append(create_event(
                    db, f"Focus: {slot['title']}", start, end,
                    description=FOCUS_DESCRIPTION, source="focus", commit=False,
                ))
        db.commit()
        return {"created": created, "edits_applied": edits}
    except Exception:
        db.rollback()
        raise


def approve_daily_plan(db: Session, day: date | None = None) -> list[CalendarEvent]:
    """Backward-compatible focus-block-only approval."""
    return apply_plan_changes(db, day, accepted_edit_ids=[])["created"]
