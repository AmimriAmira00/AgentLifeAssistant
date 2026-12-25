"""Deterministic intelligent time-blocking engine (no LLM, no writes).

Considers estimated durations, deadlines, priority, existing calendar events,
fixed vs flexible commitments, working hours, break preferences, energy levels,
persistent working preferences, and task dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import CalendarEvent, Task
from app.services import calendar_service, habit_service, task_service, work_preferences_service as wps

FOCUS_DESCRIPTION = "Approved block from the daily plan."
SLOT_GRID = timedelta(minutes=15)
MAX_DURATION = timedelta(hours=4)
LUNCH_START = time(12, 30)
LUNCH_END = time(13, 30)
# Legacy compatibility constants used by planning_service (Phase 1/2 API surface).
WORK_START = time(9, 0)
WORK_END = time(18, 0)
BREAK_MINUTES = 15
PRIORITY_RANK = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
PRIORITY_WEIGHT = {"urgent": 40, "high": 25, "medium": 10, "low": 0}


def _zone():
    return wps._zone()


def _local(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_zone())
    return value.astimezone(_zone())


def _parse_day(day: date | str | None) -> date:
    if day is None:
        return datetime.now(_zone()).date()
    if isinstance(day, datetime):
        return day.astimezone(_zone()).date()
    if isinstance(day, date):
        return day
    return date.fromisoformat(str(day))


def _parse_dt(value: datetime | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _local(value)
    return _local(datetime.fromisoformat(str(value).replace("Z", "+00:00")))


def _duration_for(task: Task) -> timedelta:
    minutes = task.estimated_minutes or 60
    minutes = max(15, min(int(minutes), int(MAX_DURATION.total_seconds() // 60)))
    minutes = ((minutes + 14) // 15) * 15
    return timedelta(minutes=minutes)


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and a_end > b_start


def _busy_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted((s, e) for s, e in intervals if e > s):
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def _ceil_grid(value: datetime) -> datetime:
    value = value.replace(second=0, microsecond=0)
    rem = value.minute % 15
    return value if rem == 0 else value + timedelta(minutes=15 - rem)


def _collect_conflicts(events: list[CalendarEvent]) -> list[dict]:
    ordered = sorted(events, key=lambda e: _local(e.start_at))
    issues = []
    for i, left in enumerate(ordered):
        for right in ordered[i + 1:]:
            ls, le, rs, re = _local(left.start_at), _local(left.end_at), _local(right.start_at), _local(right.end_at)
            if rs >= le:
                break
            if _overlaps(ls, le, rs, re):
                issues.append({
                    "event_a_id": left.id, "event_a_title": left.title,
                    "event_b_id": right.id, "event_b_title": right.title,
                    "overlap_minutes": max(0, int((min(le, re) - max(ls, rs)).total_seconds() // 60)),
                    "message": f"'{left.title}' overlaps with '{right.title}'.",
                })
    return issues


def _dependency_levels(tasks: list[Task], by_id: dict[int, Task]) -> dict[int, int]:
    levels: dict[int, int] = {}

    def level(task: Task, seen: set[int]) -> int:
        if task.id in levels:
            return levels[task.id]
        dep_id = task.depends_on_task_id
        if not dep_id or dep_id not in by_id or dep_id in seen:
            levels[task.id] = 0
            return 0
        val = 1 + level(by_id[dep_id], seen | {task.id})
        levels[task.id] = val
        return val

    for task in tasks:
        level(task, set())
    return levels


def _is_demanding(task: Task) -> bool:
    return task.priority in {"urgent", "high"} or task.energy_level == "high"


def _event_dict(event: CalendarEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "title": event.title,
        "start": _local(event.start_at).isoformat(),
        "end": _local(event.end_at).isoformat(),
        "source": event.source,
        "source_provider": getattr(event, "source_provider", None),
        "is_flexible": bool(event.is_flexible),
        "is_focus_block": event.description == FOCUS_DESCRIPTION or event.title.startswith("Focus: "),
        "is_read_only": event.source != "local",
    }


@dataclass
class _Slot:
    start: datetime
    end: datetime
    score: float
    reason: str


def _choose_slot(
    *,
    task: Task,
    duration: timedelta,
    day: date,
    work_start: datetime,
    work_end: datetime,
    busy: list[tuple[datetime, datetime]],
    lunch: tuple[datetime, datetime],
    deadline: datetime | None,
    earliest: datetime,
    prefs: dict,
    peak_window: tuple[datetime, datetime] | None,
    study_window: tuple[datetime, datetime] | None,
    activity_days: dict,
    demanding_used: int,
) -> _Slot | None:
    if not prefs["workdays"] or str(day.weekday()) not in [d.strip() for d in prefs["workdays"].split(",")]:
        return None
    category = (task.category or "").strip().lower()
    allowed_days = activity_days.get(category)
    if allowed_days and str(day.weekday()) not in [d.strip() for d in allowed_days.split(",")]:
        return None
    demanding = _is_demanding(task)
    if demanding and demanding_used >= int(prefs["demanding_tasks_per_day"]):
        return None

    limit_end = work_end
    if deadline is not None:
        limit_end = min(limit_end, deadline)
    cursor = _ceil_grid(max(work_start, earliest))
    deadline_reason = ""
    if deadline is not None and deadline < work_end:
        deadline_reason = " scheduled before its deadline"
    best: _Slot | None = None
    while cursor + duration <= limit_end:
        end = cursor + duration
        blocked = next(((s, e) for s, e in busy if _overlaps(cursor, end, s, e)), None)
        if blocked:
            cursor = _ceil_grid(blocked[1])
            continue
        if _overlaps(cursor, end, *lunch):
            cursor = _ceil_grid(lunch[1])
            continue
        score = float(PRIORITY_WEIGHT.get(task.priority, 0))
        reasons = ["priority"]
        if deadline is not None:
            hours_left = (deadline - cursor).total_seconds() / 3600
            if hours_left <= 24:
                score += 30
                reasons.append("deadline within 24h")
            elif hours_left <= 48:
                score += 15
                reasons.append("deadline within 48h")
        if deadline_reason:
            reasons.append("deadline constraint")
        if peak_window and _overlaps(cursor, end, *peak_window):
            overlap = (min(end, peak_window[1]) - max(cursor, peak_window[0])).total_seconds() / 60
            if task.energy_level == "high":
                score += 20 + overlap / 30
                reasons.append("high-energy work in peak window")
            elif task.energy_level == "medium":
                score += 6
                reasons.append("peak window")
            else:
                score -= 8
                reasons.append("low-energy work outside peak preferred")
        if task.energy_level == "low" and peak_window and not _overlaps(cursor, end, *peak_window):
            score += 10
            reasons.append("low-energy work outside peak")
        if category == "study" and study_window and _overlaps(cursor, end, *study_window):
            score += 15
            reasons.append("preferred study period")
        if allowed_days:
            score += 8
            reasons.append(f"preferred day for {category}")
        # Prefer compact schedules from the start of the working day, without random spread.
        score -= (cursor - work_start).total_seconds() / 3600
        if best is None or score > best.score + 1e-6:
            best = _Slot(cursor, end, score, ", ".join(reasons))
        cursor += SLOT_GRID
    return best


def build_time_blocks(
    db: Session,
    start_day: date | str | None = None,
    *,
    days: int = 1,
    task_ids: list[int] | None = None,
    project_id: int | None = None,
    include_habits: bool = True,
    ignore_focus_blocks: bool = False,
    exclude_task_ids: list[int] | None = None,
    pinned_blocks: list[dict] | None = None,
    extra_busy: list[dict] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Propose a realistic multi-day time-block schedule. Never writes to the DB."""
    start = _parse_day(start_day)
    days = max(1, min(int(days or 1), 7))
    horizon_end = datetime.combine(start + timedelta(days=days), time.min, tzinfo=_zone())
    horizon_start = datetime.combine(start, time.min, tzinfo=_zone())
    now = _local(now) if now is not None else datetime.now(_zone())

    all_tasks = task_service.get_tasks(db, include_completed=True)
    by_id = {t.id: t for t in all_tasks}
    selected = [t for t in all_tasks if t.status in {"pending", "in_progress", "blocked"}]
    if task_ids is not None:
        wanted = set(int(i) for i in task_ids)
        # Include prerequisites for dependency reasoning without scheduling them unless requested.
        selected = [t for t in selected if t.id in wanted]
    if project_id is not None:
        selected = [t for t in selected if t.project_id == project_id]
    if exclude_task_ids:
        excluded = {int(i) for i in exclude_task_ids if i is not None}
        selected = [t for t in selected if t.id not in excluded]
    selected_ids = {t.id for t in selected}

    events = calendar_service.get_events(db, horizon_start, horizon_end)
    conflicts = _collect_conflicts(events)
    fixed_events = []
    busy: list[tuple[datetime, datetime]] = []
    for event in events:
        info = _event_dict(event)
        is_focus = info["is_focus_block"]
        if is_focus and ignore_focus_blocks:
            continue
        # Only fixed commitments and externally managed events are immovable; flexible local
        # events are reported as commitments but may be moved when proposing new blocks.
        fixed = (not event.is_flexible) or event.source != "local" or is_focus
        info["is_fixed"] = fixed
        fixed_events.append(info)
        if fixed:
            busy.append((_local(event.start_at), _local(event.end_at)))

    for item in extra_busy or []:
        s, e = _parse_dt(item.get("start")), _parse_dt(item.get("end"))
        if s and e and e > s:
            busy.append((s, e))

    # Pinned blocks keep unaffected commitments in place during partial replanning.
    for pinned in pinned_blocks or []:
        s, e = _parse_dt(pinned.get("start")), _parse_dt(pinned.get("end"))
        if s and e and e > s:
            busy.append((s, e))
            fixed_events.append({
                "id": pinned.get("event_id"),
                "title": pinned.get("title") or "Preserved focus block",
                "start": s.isoformat(), "end": e.isoformat(),
                "source": "local", "is_flexible": True, "is_focus_block": True,
                "is_read_only": False, "is_fixed": True, "is_preserved": True,
            })

    # Habit occurrences stay separate from ordinary tasks.
    habit_occurrences = habit_service.occurrences_for_range(db, start, days) if include_habits else []
    habit_blocks = []
    for occ in habit_occurrences:
        habit_blocks.append({**occ, "included_in_calendar": bool(occ.get("on_calendar"))})
        if occ.get("on_calendar") and occ.get("start") and occ.get("end"):
            busy.append((_parse_dt(occ["start"]), _parse_dt(occ["end"])))

    # Blocked tasks: dependency incomplete (or prerequisite not selected for scheduling).
    levels = _dependency_levels(selected, by_id)
    blocked_reasons: list[dict] = []
    eligible: list[Task] = []
    for task in selected:
        dep_id = task.depends_on_task_id
        if dep_id:
            dep = by_id.get(dep_id)
            if dep is None or dep.status != "completed":
                blocked_reasons.append({
                    "id": task.id, "title": task.title, "depends_on_task_id": dep_id,
                    "reason": f"Blocked by dependency '{dep.title if dep else '#' + str(dep_id)}' (status: {dep.status if dep else 'missing'}).",
                })
                continue
        eligible.append(task)

    def task_sort_key(t: Task):
        due = _local(t.due_at) if t.due_at else datetime.max.replace(tzinfo=_zone())
        return (levels.get(t.id, 0), 0 if (t.due_at and t.due_at < now) else 1, due, PRIORITY_RANK.get(t.priority, 4), -int(t.estimated_minutes or 60), t.id)

    ordered = sorted(eligible, key=task_sort_key)
    busy = _busy_intervals(busy)
    blocks: list[dict] = []
    breaks: list[dict] = []
    unscheduled: list[dict] = []
    day_windows: list[dict] = []
    continuous_by_day: dict[str, int] = {}
    demanding_by_day: dict[str, int] = {}
    blocks_by_task: dict[int, dict] = {}
    effective_prefs = wps.windows_for_day(db, start)["preferences"]

    for offset in range(days):
        day = start + timedelta(days=offset)
        win = wps.windows_for_day(db, day)
        prefs = win["preferences"]
        work = win["work_window"]
        study = win["study_window"]
        peak = win["peak_window"]
        ww = {
            "day": day.isoformat(),
            "is_workday": win["is_workday"],
            "work_start": work[0].isoformat() if work else None,
            "work_end": work[1].isoformat() if work else None,
            "study_start": study[0].isoformat() if study else None,
            "study_end": study[1].isoformat() if study else None,
            "peak_start": peak[0].isoformat() if peak else None,
            "peak_end": peak[1].isoformat() if peak else None,
        }
        day_windows.append(ww)
        if work:
            lunch = (
                datetime.combine(day, LUNCH_START, tzinfo=_zone()),
                datetime.combine(day, LUNCH_END, tzinfo=_zone()),
            )
            if _overlaps(*work, *lunch):
                busy = _busy_intervals(busy + [lunch])
                breaks.append({"day": day.isoformat(), "start": lunch[0].isoformat(), "end": lunch[1].isoformat(), "kind": "meal", "reason": "Midday meal break"})

    def add_break_if_needed(day: date, work: tuple[datetime, datetime], end: datetime, block_minutes: int) -> None:
        key = day.isoformat()
        prefs = wps.get_work_preferences(db)
        cont = continuous_by_day.get(key, 0) + block_minutes
        need = cont >= int(prefs["max_continuous_minutes"]) or block_minutes >= int(prefs["break_frequency_minutes"])
        if not need or int(prefs["break_duration_minutes"]) <= 0:
            continuous_by_day[key] = cont
            return
        b_start = end
        b_end = end + timedelta(minutes=int(prefs["break_duration_minutes"]))
        if b_end <= work[1] and not any(_overlaps(b_start, b_end, s, e) for s, e in busy):
            busy.append((b_start, b_end))
            busy.sort()
            breaks.append({
                "day": key, "start": b_start.isoformat(), "end": b_end.isoformat(),
                "kind": "break", "reason": f"Break after {cont} minutes of continuous work",
            })
            continuous_by_day[key] = 0
        else:
            continuous_by_day[key] = cont

    for task in ordered:
        duration = _duration_for(task)
        deadline = _local(task.due_at) if task.due_at else None
        dep_id = task.depends_on_task_id
        dep_block = blocks_by_task.get(dep_id) if dep_id else None
        dep_finish = _parse_dt(dep_block["end"]) if dep_block else None
        category = (task.category or "").strip().lower()
        prefs = effective_prefs
        allowed_days = {}
        if prefs["preferred_activity_days"]:
            import json
            try:
                allowed_days = json.loads(prefs["preferred_activity_days"])
            except json.JSONDecodeError:
                allowed_days = {}
        chosen: _Slot | None = None
        chosen_day: date | None = None
        chosen_window = None
        skip_reason = None

        for offset in range(days):
            day = start + timedelta(days=offset)
            win = wps.windows_for_day(db, day)
            work = win["work_window"]
            if work is None:
                continue
            day_key = day.isoformat()
            if allowed_days.get(category) and str(day.weekday()) not in [d.strip() for d in allowed_days[category].split(",")]:
                skip_reason = f"Category '{category}' is only preferred on days {allowed_days[category]}."
                continue
            # Only exclude elapsed time on the actual current day; historical/future
            # planning dates use their full working window.
            earliest = max(work[0], now) if day == now.date() else work[0]
            if dep_finish is not None:
                earliest = max(earliest, dep_finish)
            if deadline is not None and deadline <= earliest:
                skip_reason = "Deadline has passed or falls before its dependency finishes."
                continue
            slot = _choose_slot(
                task=task, duration=duration, day=day,
                work_start=work[0], work_end=work[1], busy=busy,
                lunch=(datetime.combine(day, LUNCH_START, tzinfo=_zone()), datetime.combine(day, LUNCH_END, tzinfo=_zone())),
                deadline=deadline, earliest=earliest, prefs=prefs,
                peak_window=win["peak_window"], study_window=win["study_window"],
                activity_days=allowed_days, demanding_used=demanding_by_day.get(day_key, 0),
            )
            if slot is not None:
                chosen, chosen_day, chosen_window = slot, day, work
                break
        if chosen is None or chosen_day is None or chosen_window is None:
            reason = skip_reason
            if not reason:
                if all(not w["is_workday"] for w in day_windows):
                    reason = "No working days in this horizon (check preferred workdays)."
                elif deadline is not None and deadline < horizon_start:
                    reason = "Deadline is before this planning horizon."
                elif _is_demanding(task) and all(demanding_by_day.get((start + timedelta(days=o)).isoformat(), 0) >= int(prefs["demanding_tasks_per_day"]) for o in range(days)):
                    reason = f"Demanding-task daily limit ({prefs['demanding_tasks_per_day']}) reached."
                else:
                    reason = "No feasible slot fits duration, deadlines, working hours, breaks and fixed commitments."
            unscheduled.append({
                "id": task.id, "title": task.title, "priority": task.priority,
                "status": task.status, "estimated_minutes": task.estimated_minutes or 60,
                "energy_level": task.energy_level, "project_id": task.project_id,
                "due_at": task.due_at.isoformat() if task.due_at else None,
                "reason": reason,
            })
            continue

        block = {
            "task_id": task.id,
            "title": task.title,
            "priority": task.priority,
            "status": task.status,
            "energy_level": task.energy_level,
            "category": task.category,
            "project_id": task.project_id,
            "estimated_minutes": task.estimated_minutes or 60,
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "start": chosen.start.isoformat(),
            "end": chosen.end.isoformat(),
            "day": chosen_day.isoformat(),
            "fit_score": round(chosen.score, 2),
            "reason": chosen.reason,
        }
        blocks.append(block)
        blocks_by_task[task.id] = block
        busy.append((chosen.start, chosen.end))
        busy.sort()
        day_key = chosen_day.isoformat()
        add_break_if_needed(chosen_day, chosen_window, chosen.end, int(duration.total_seconds() // 60))
        if _is_demanding(task):
            demanding_by_day[day_key] = demanding_by_day.get(day_key, 0) + 1

    blocks.sort(key=lambda b: b["start"])
    breaks.sort(key=lambda b: b["start"])
    feasible = not unscheduled and not blocked_reasons
    explanation_parts = []
    if blocks:
        explanation_parts.append(f"Placed {len(blocks)} task block(s) using estimated durations, deadlines, priority, dependencies, working hours, breaks and fixed commitments.")
    else:
        explanation_parts.append("No task blocks could be placed in this horizon.")
    if blocked_reasons:
        explanation_parts.append(f"{len(blocked_reasons)} task(s) are blocked by incomplete dependencies.")
    if unscheduled:
        explanation_parts.append(f"{len(unscheduled)} task(s) did not fit feasibly; see reasons below.")
    if conflicts:
        explanation_parts.append(f"{len(conflicts)} existing calendar overlap(s) detected.")
    if habit_blocks:
        explanation_parts.append(f"{len(habit_blocks)} habit occurrence(s) are tracked separately from tasks.")
    return {
        "start_day": start.isoformat(),
        "days": days,
        "timezone": settings.timezone,
        "horizon_start": horizon_start.isoformat(),
        "horizon_end": horizon_end.isoformat(),
        "feasible": feasible,
        "work_windows": day_windows,
        "preferences_used": {
            k: v for k, v in wps.get_work_preferences(db).items() if k != "is_customized"
        },
        "fixed_events": fixed_events,
        "habit_occurrences": habit_blocks,
        "blocks": blocks,
        "breaks": breaks,
        "unscheduled_tasks": unscheduled,
        "blocked_tasks": blocked_reasons,
        "conflicts": conflicts,
        "explanation": " ".join(explanation_parts),
        "basis": "All times are deterministic estimates from saved tasks/events/preferences; no LLM math and no writes.",
    }
