"""Optional habits and recurring routines (kept separate from ordinary tasks)."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import ActivityLog, Habit, HabitCompletion, utcnow
from app.services import work_preferences_service as wps

SCHEDULE_TYPES = {"daily", "weekly", "custom", "morning_routine", "evening_routine"}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _zone():
    return wps._zone()


def _parse_day(value: date | str | None) -> date:
    if value is None:
        return datetime.now(_zone()).date()
    if isinstance(value, datetime):
        return value.astimezone(_zone()).date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _validate_time(value: str | None, field: str = "time_of_day") -> str | None:
    if value is None or not str(value).strip():
        return None
    v = str(value).strip()
    if not _TIME_RE.match(v):
        raise ValueError(f"{field} must be HH:MM (24-hour).")
    return v


def _validate_days(value: str | None, field: str = "schedule_days") -> str | None:
    if value is None or not str(value).strip():
        return None
    v = str(value).strip()
    if v.startswith("every:"):
        n = v.split(":", 1)[1]
        if n.isdigit() and int(n) > 0:
            return f"every:{int(n)}"
        raise ValueError(f"{field} 'every:N' requires a positive whole number of days.")
    parts = [p.strip() for p in v.split(",") if p.strip()]
    days = []
    for p in parts:
        if not p.isdigit() or int(p) not in range(7):
            raise ValueError(f"{field} must be weekday numbers 0-6 (Monday=0) or 'every:N'.")
        if int(p) not in days:
            days.append(int(p))
    return ",".join(str(d) for d in sorted(days)) if days else None


def _validate_schedule(schedule_type: str, schedule_days: str | None) -> str | None:
    st = (schedule_type or "daily").strip().lower()
    if st not in SCHEDULE_TYPES:
        raise ValueError("Habit schedule_type must be daily, weekly, custom, morning_routine, or evening_routine.")
    days = _validate_days(schedule_days)
    if st == "weekly" and not days:
        raise ValueError("Weekly habits require schedule_days (e.g. '0,2,4').")
    if st == "weekly" and days and days.startswith("every:"):
        raise ValueError("Weekly habits require weekday numbers 0-6, not 'every:N'.")
    return days


def _log(db: Session, action: str, habit: Habit, detail: str | None = None) -> None:
    db.add(ActivityLog(action=action, entity_type="habit", entity_id=str(habit.id), detail=(detail or habit.name)[:500]))


def create_habit(
    db: Session,
    name: str,
    description: str | None = None,
    schedule_type: str = "daily",
    schedule_days: str | None = None,
    time_of_day: str | None = None,
    duration_minutes: int | None = None,
    category: str | None = None,
    is_active: bool = True,
    show_on_calendar: bool = False,
    reminder_enabled: bool = False,
) -> Habit:
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise ValueError("Habit name must be 1-200 characters.")
    days = _validate_schedule(schedule_type, schedule_days)
    if duration_minutes is not None:
        if isinstance(duration_minutes, bool) or not isinstance(duration_minutes, int) or duration_minutes < 1 or duration_minutes > 480:
            raise ValueError("duration_minutes must be between 1 and 480.")
    row = Habit(
        name=name,
        description=(description.strip() if isinstance(description, str) and description.strip() else None),
        schedule_type=(schedule_type or "daily").strip().lower(),
        schedule_days=days,
        time_of_day=_validate_time(time_of_day),
        duration_minutes=duration_minutes,
        category=(category.strip().lower()[:80] if isinstance(category, str) and category.strip() else None),
        is_active=bool(is_active),
        show_on_calendar=bool(show_on_calendar),
        reminder_enabled=bool(reminder_enabled),
    )
    db.add(row)
    try:
        db.flush()
        _log(db, "habit.created", row)
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return row


def get_habit(db: Session, habit_id: int) -> Habit:
    row = db.get(Habit, habit_id)
    if row is None:
        raise ValueError("Habit not found.")
    return row


def get_habits(db: Session, active_only: bool = False) -> list[Habit]:
    query = select(Habit).order_by(Habit.name)
    if active_only:
        query = query.where(Habit.is_active.is_(True))
    return list(db.scalars(query).all())


def update_habit(db: Session, habit_id: int, **changes) -> Habit:
    row = get_habit(db, habit_id)
    allowed = {
        "name", "description", "schedule_type", "schedule_days", "time_of_day",
        "duration_minutes", "category", "is_active", "show_on_calendar", "reminder_enabled",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"Cannot update: {', '.join(sorted(unknown))}.")
    if "name" in changes and changes["name"] is not None:
        name = str(changes["name"]).strip()
        if not name or len(name) > 200:
            raise ValueError("Habit name must be 1-200 characters.")
        row.name = name
    if "description" in changes:
        desc = changes["description"]
        row.description = desc.strip() if isinstance(desc, str) and desc.strip() else None
    new_type = changes.get("schedule_type", row.schedule_type)
    new_days = changes.get("schedule_days", row.schedule_days)
    if "schedule_type" in changes or "schedule_days" in changes:
        row.schedule_type = str(new_type).strip().lower()
        row.schedule_days = _validate_schedule(row.schedule_type, new_days)
    if "time_of_day" in changes:
        row.time_of_day = _validate_time(changes["time_of_day"])
    if "duration_minutes" in changes:
        val = changes["duration_minutes"]
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 1 or val > 480):
            raise ValueError("duration_minutes must be between 1 and 480.")
        row.duration_minutes = val
    if "category" in changes:
        cat = changes["category"]
        row.category = cat.strip().lower()[:80] if isinstance(cat, str) and cat.strip() else None
    for flag in ("is_active", "show_on_calendar", "reminder_enabled"):
        if flag in changes and changes[flag] is not None:
            setattr(row, flag, bool(changes[flag]))
    row.updated_at = utcnow()
    _log(db, "habit.updated", row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return row


def delete_habit(db: Session, habit_id: int) -> None:
    row = get_habit(db, habit_id)
    _log(db, "habit.deleted", row)
    db.delete(row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def _created_local_date(habit: Habit) -> date:
    created = habit.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return created.astimezone(_zone()).date()


def scheduled_on(habit: Habit, day: date) -> bool:
    if not habit.is_active:
        return False
    st = habit.schedule_type
    if st in {"daily", "morning_routine", "evening_routine"}:
        return True
    days = habit.schedule_days or ""
    if st == "weekly":
        return str(day.weekday()) in [d.strip() for d in days.split(",") if d.strip()]
    if st == "custom":
        if days.startswith("every:"):
            try:
                interval = int(days.split(":", 1)[1])
            except ValueError:
                return False
            delta = (day - _created_local_date(habit)).days
            return delta >= 0 and delta % interval == 0
        return str(day.weekday()) in [d.strip() for d in days.split(",") if d.strip()]
    return False


def completions_map(db: Session, habit_id: int | None = None, since: date | None = None) -> dict[tuple[int, str], HabitCompletion]:
    query = select(HabitCompletion)
    if habit_id is not None:
        query = query.where(HabitCompletion.habit_id == habit_id)
    if since is not None:
        query = query.where(HabitCompletion.completed_on >= since.isoformat())
    rows = db.scalars(query).all()
    return {(r.habit_id, r.completed_on): r for r in rows}


def complete_habit(db: Session, habit_id: int, on_date: date | str | None = None, note: str | None = None) -> dict[str, Any]:
    habit = get_habit(db, habit_id)
    day = _parse_day(on_date)
    key = day.isoformat()
    row = db.scalar(select(HabitCompletion).where(HabitCompletion.habit_id == habit_id, HabitCompletion.completed_on == key))
    if row is None:
        row = HabitCompletion(habit_id=habit_id, completed_on=key, completed_at=utcnow(), note=note)
        db.add(row)
        _log(db, "habit.completed", habit, f"{habit.name} on {key}")
    elif note:
        row.note = note
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"habit_id": habit_id, "completed_on": key, "completed": True}


def undo_completion(db: Session, habit_id: int, on_date: date | str | None = None) -> dict[str, Any]:
    get_habit(db, habit_id)
    key = _parse_day(on_date).isoformat()
    row = db.scalar(select(HabitCompletion).where(HabitCompletion.habit_id == habit_id, HabitCompletion.completed_on == key))
    if row is not None:
        db.delete(row)
        db.commit()
    return {"habit_id": habit_id, "completed_on": key, "completed": False}


def occurrences_for_range(db: Session, start: date | str, days: int = 1) -> list[dict[str, Any]]:
    """Habit occurrences in a date range; separate from ordinary tasks."""
    start = _parse_day(start)
    days = max(1, min(int(days or 1), 30))
    habits = get_habits(db, active_only=True)
    done = completions_map(db, since=start - timedelta(days=1))
    out: list[dict[str, Any]] = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        key = day.isoformat()
        for habit in habits:
            if not scheduled_on(habit, day):
                continue
            minutes = habit.duration_minutes or (30 if habit.schedule_type in {"morning_routine", "evening_routine"} else 15)
            start_at = None
            end_at = None
            if habit.time_of_day:
                hh, mm = habit.time_of_day.split(":")
                start_at = datetime.combine(day, time(int(hh), int(mm)), tzinfo=_zone())
                end_at = start_at + timedelta(minutes=minutes)
            on_calendar = bool(habit.show_on_calendar and start_at is not None)
            out.append({
                "habit_id": habit.id,
                "title": habit.name,
                "schedule_type": habit.schedule_type,
                "date": key,
                "time_of_day": habit.time_of_day,
                "duration_minutes": minutes,
                "category": habit.category,
                "start": start_at.isoformat() if start_at else None,
                "end": end_at.isoformat() if end_at else None,
                "on_calendar": on_calendar,
                "reminder_enabled": bool(habit.reminder_enabled),
                "completed": (habit.id, key) in done,
            })
    out.sort(key=lambda o: (o["date"], o["time_of_day"] or "23:59", o["title"]))
    return out


def habit_status(db: Session, habit_id: int, on_date: date | str | None = None, lookback: int = 60) -> dict[str, Any]:
    habit = get_habit(db, habit_id)
    today = _parse_day(on_date)
    lookback = max(7, min(int(lookback or 60), 365))
    done = completions_map(db, habit_id, since=today - timedelta(days=lookback + 1))
    scheduled = [today - timedelta(days=i) for i in range(lookback, -1, -1) if scheduled_on(habit, today - timedelta(days=i))]
    completed_dates = {d for d in scheduled if (habit.id, d.isoformat()) in done}
    missed = [d.isoformat() for d in reversed(scheduled) if d not in completed_dates][:10]

    # Current streak: if today is scheduled but not yet completed, start from yesterday.
    cursor = today
    if today in scheduled and today not in completed_dates:
        cursor = today - timedelta(days=1)
    streak = 0
    while cursor >= today - timedelta(days=lookback) and scheduled_on(habit, cursor):
        if (habit.id, cursor.isoformat()) in done:
            streak += 1
            cursor -= timedelta(days=1)
        else:
            break

    longest = 0
    run = 0
    for d in scheduled:
        if d in completed_dates:
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return {
        "habit_id": habit.id,
        "name": habit.name,
        "schedule_type": habit.schedule_type,
        "schedule_days": habit.schedule_days,
        "time_of_day": habit.time_of_day,
        "is_active": habit.is_active,
        "show_on_calendar": habit.show_on_calendar,
        "reminder_enabled": habit.reminder_enabled,
        "scheduled_today": scheduled_on(habit, today),
        "completed_today": (habit.id, today.isoformat()) in done,
        "streak": streak,
        "longest_streak": longest,
        "scheduled_in_window": len(scheduled),
        "completed_in_window": len(completed_dates),
        "consistency_percent": round(len(completed_dates) / len(scheduled) * 100) if scheduled else 0,
        "missed_dates": missed,
    }


def habit_summary(db: Session, on_date: date | str | None = None, lookback: int = 60) -> dict[str, Any]:
    today = _parse_day(on_date)
    statuses = [habit_status(db, h.id, on_date=today, lookback=lookback) for h in get_habits(db)]
    scheduled = sum(1 for s in statuses if s["scheduled_today"])
    done = sum(1 for s in statuses if s["completed_today"])
    return {
        "date": today.isoformat(),
        "habits": statuses,
        "due_today": scheduled,
        "completed_today": done,
        "missed_total": sum(len(s["missed_dates"]) for s in statuses),
        "basis": "Completion tracking and streaks are confirmed from recorded habit completions; consistency covers the lookback window only.",
    }
