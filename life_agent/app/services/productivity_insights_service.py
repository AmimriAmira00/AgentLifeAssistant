"""Deterministic productivity insights grounded in real stored data (no scores, no LLM)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import CalendarEvent, Task
from app.services import habit_service, project_service, time_blocking_service as tbs, work_preferences_service as wps

FOCUS_DESCRIPTION = tbs.FOCUS_DESCRIPTION


def _zone():
    return wps._zone()


def _local(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_zone())
    return value.astimezone(_zone())


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _minutes(value: datetime | None) -> float | None:
    return value.minute + value.hour * 60 + value.second / 60 if value else None


def generate_insights(
    db: Session,
    week_start: date | str | None = None,
    *,
    weeks: int = 4,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    today = _local(now).date()
    end_date = _week_start(today) + timedelta(days=7)
    if isinstance(week_start, str):
        anchor = date.fromisoformat(week_start)
    else:
        anchor = week_start or _week_start(today)
    weeks = max(1, min(int(weeks or 4), 12))
    start_date = anchor - timedelta(days=0)
    horizon_start = datetime.combine(start_date, time.min, tzinfo=_zone())
    horizon_end = datetime.combine(end_date, time.min, tzinfo=_zone())

    tasks = list(db.scalars(select(Task)).all())
    events = list(db.scalars(select(CalendarEvent).where(CalendarEvent.start_at < horizon_end, CalendarEvent.end_at > horizon_start)).all())
    focus_events = [e for e in events if e.description == FOCUS_DESCRIPTION or e.title.startswith("Focus: ")]
    tasks_by_id = {t.id: t for t in tasks}

    # Planned work from scheduled focus blocks (deterministic calendar facts).
    planned_by_day: dict[str, int] = defaultdict(int)
    planned_by_category: dict[str, int] = defaultdict(int)
    planned_minutes_by_task: dict[int, int] = defaultdict(int)
    for e in focus_events:
        mins = max(0, int((e.end_at - e.start_at).total_seconds() // 60))
        day_key = _local(e.start_at).date().isoformat()
        planned_by_day[day_key] += mins
        task_title = e.title[len("Focus: "):] if e.title.startswith("Focus: ") else ""
        task = next((t for t in tasks if t.title == task_title), None)
        cat = (task.category or "uncategorized").strip().lower() if task else "uncategorized"
        planned_by_category[cat] += mins
        if task:
            planned_minutes_by_task[task.id] += mins

    # Completions during window.
    completed = []
    for t in tasks:
        if t.status != "completed" or not t.completed_at:
            continue
        done = _local(t.completed_at)
        if horizon_start <= t.completed_at < horizon_end:
            completed.append((t, done))
    completed_by_day: dict[str, int] = defaultdict(int)
    for _, done in completed:
        completed_by_day[done.date().isoformat()] += 1

    planned_task_ids = set(planned_minutes_by_task)
    completed_planned = [t for t, _ in completed if t.id in planned_task_ids]
    completed_unplanned = [t for t, _ in completed if t.id not in planned_task_ids]
    still_pending = [t for t in tasks if t.id in planned_task_ids and t.status not in {"completed", "cancelled"}]

    # Completion latency and estimated vs actual duration.
    latencies = []
    for t, done in completed:
        created = _local(t.created_at) if t.created_at else None
        if created:
            latencies.append(max(0, (done - created).total_seconds() / 3600))
    avg_completion_hours = round(sum(latencies) / len(latencies), 1) if latencies else None

    estimates = []
    overruns = []
    for t, _ in completed:
        if t.estimated_minutes and t.actual_minutes is not None:
            est, act = int(t.estimated_minutes), int(t.actual_minutes)
            estimates.append({"task_id": t.id, "title": t.title, "estimated_minutes": est, "actual_minutes": act, "delta_minutes": act - est})
            if est > 0 and act > est * 1.25:
                overruns.append({"task_id": t.id, "title": t.title, "estimated_minutes": est, "actual_minutes": act, "overrun_percent": round((act - est) / est * 100)})
    avg_estimated = round(sum(e["estimated_minutes"] for e in estimates) / len(estimates), 1) if estimates else None
    avg_actual = round(sum(e["actual_minutes"] for e in estimates) / len(estimates), 1) if estimates else None

    # Actual time allocation by category from completed tasks with actual_minutes.
    actual_by_category: dict[str, int] = defaultdict(int)
    for t, _ in completed:
        if t.actual_minutes:
            actual_by_category[(t.category or "uncategorized").strip().lower()] += int(t.actual_minutes)

    # Postponements and overdue trends.
    postponed = [t for t in tasks if (t.postponed_count or 0) > 0]
    overdue = [t for t in tasks if t.status not in {"completed", "cancelled"} and t.due_at and _local(t.due_at) < now]
    weekly_overdue: list[dict[str, Any]] = []
    for i in range(weeks):
        w_start = start_date + timedelta(days=7 * i)
        w_end = min(w_start + timedelta(days=7), end_date)
        if w_start >= end_date:
            break
        w_completed = sum(1 for _, done in completed if w_start <= done.date() < w_end)
        w_planned = sum(v for k, v in planned_by_day.items() if w_start <= date.fromisoformat(k) < w_end)
        w_overdue = sum(1 for t in overdue if t.due_at and w_start <= _local(t.due_at).date() < w_end)
        weekly_overdue.append({
            "week_start": w_start.isoformat(),
            "week_end": w_end.isoformat(),
            "completed_tasks": w_completed,
            "planned_focus_minutes": w_planned,
            "currently_overdue_due_this_week": w_overdue,
        })

    # Available capacity from preferences.
    prefs = wps.get_work_preferences(db)
    daily_minutes = 0
    if prefs["work_start"] and prefs["work_end"]:
        fmt = lambda s: datetime.strptime(s, "%H:%M")
        daily_minutes = max(0, int((fmt(prefs["work_end"]) - fmt(prefs["work_start"])).total_seconds() // 60))
    workdays = len([d for d in prefs["workdays"].split(",") if d])
    weekly_capacity_minutes = daily_minutes * workdays

    # Unrealistic planning signals (plain observations, no score).
    signals = []
    if overruns:
        signals.append(f"{len(overruns)} completed task(s) took more than 25% longer than estimated; consider raising estimates or splitting them.")
    if postponed:
        signals.append(f"{len(postponed)} task(s) have been explicitly postponed ({sum(int(t.postponed_count or 0) for t in postponed)} postponements total).")
    heavy_days = [(d, m) for d, m in sorted(planned_by_day.items()) if weekly_capacity_minutes and m > daily_minutes]
    if heavy_days:
        signals.append(f"Scheduled focus minutes exceeded preferred daily work window on {len(heavy_days)} day(s): " + ", ".join(f"{d} ({m} min)" for d, m in heavy_days[:5]) + ".")
    if still_pending:
        signals.append(f"{len(still_pending)} task(s) had approved focus blocks but are still not completed.")
    if overdue:
        signals.append(f"{len(overdue)} active task(s) are past their deadline.")
    if not signals:
        signals.append("No unrealistic-planning signals detected in this window; data may be too sparse to judge.")

    habit_data = habit_service.habit_summary(db, on_date=today, lookback=60)
    projects = project_service.list_project_summaries(db, now=now)

    return {
        "window_start": start_date.isoformat(),
        "window_end": end_date.isoformat(),
        "generated_at": now.isoformat(),
        "timezone": wps.settings.timezone,
        "completed_vs_planned": {
            "completed_in_window": len(completed),
            "completed_with_focus_block": len(completed_planned),
            "completed_without_focus_block": len(completed_unplanned),
            "planned_focus_blocks": len(focus_events),
            "planned_focus_minutes": sum(planned_by_day.values()),
            "planned_tasks_still_open": len(still_pending),
            "completion_rate_of_planned_tasks_percent": round(len(completed_planned) / len(planned_task_ids) * 100) if planned_task_ids else None,
            "basis": "Planned = approved focus blocks on the calendar; completed = tasks marked completed in the window.",
        },
        "postponed_tasks": {
            "count": len(postponed),
            "total_postponements": sum(int(t.postponed_count or 0) for t in postponed),
            "tasks": [{"id": t.id, "title": t.title, "postponed_count": int(t.postponed_count or 0), "due_at": t.due_at.isoformat() if t.due_at else None} for t in sorted(postponed, key=lambda x: -(x.postponed_count or 0))[:20]],
        },
        "completion_time": {
            "average_hours_from_created_to_completed": avg_completion_hours,
            "sample_size": len(latencies),
            "basis": "Elapsed time between task creation and completion timestamp; not time spent working.",
        },
        "estimated_vs_actual": {
            "average_estimated_minutes": avg_estimated,
            "average_actual_minutes": avg_actual,
            "sample_size": len(estimates),
            "overruns": sorted(overruns, key=lambda x: -x["overrun_percent"])[:20],
            "comparisons": estimates[:30],
            "basis": "Only completed tasks with both estimated_minutes and actual_minutes recorded.",
        },
        "weekly_workload": {
            "planned_focus_minutes_by_day": dict(sorted(planned_by_day.items())),
            "completed_tasks_by_day": dict(sorted(completed_by_day.items())),
            "preferred_daily_work_minutes": daily_minutes,
            "preferred_weekly_work_minutes": weekly_capacity_minutes,
            "by_week": weekly_overdue,
        },
        "project_progress": [
            {
                "id": p["id"], "name": p["name"], "status": p["status"],
                "progress_percent": p["progress_percent"], "completion_percent": p["completion_percent"],
                "active_tasks": p["active_tasks"], "blocked_tasks": len(p["blocked_tasks"]),
                "is_overdue": p["is_overdue"], "due_at": p["due_at"],
            }
            for p in projects
        ],
        "overdue_trends": {
            "currently_overdue": len(overdue),
            "by_week": weekly_overdue,
            "tasks": [{"id": t.id, "title": t.title, "due_at": t.due_at.isoformat() if t.due_at else None, "priority": t.priority} for t in sorted(overdue, key=lambda x: x.due_at)[:20]],
        },
        "time_allocation_by_category": {
            "planned_focus_minutes": dict(sorted(planned_by_category.items())),
            "actual_completed_minutes": dict(sorted(actual_by_category.items())),
            "basis": "Planned from approved focus blocks; actual from completed tasks' actual_minutes.",
        },
        "habit_consistency": {
            "due_today": habit_data["due_today"],
            "completed_today": habit_data["completed_today"],
            "habits": [
                {"name": h["name"], "streak": h["streak"], "consistency_percent": h["consistency_percent"], "missed_dates": h["missed_dates"][:5]}
                for h in habit_data["habits"]
            ],
        },
        "unrealistic_planning_signals": signals,
        "note": "No productivity score is computed: counts, durations and percentages are reported separately with their basis so they cannot be misread as a rating.",
    }
