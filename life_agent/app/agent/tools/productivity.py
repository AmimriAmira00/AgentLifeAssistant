"""Phase 3 agent tools: grounded productivity Q&A, time blocking, replanning, projects, habits."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from langchain_core.tools import tool
from sqlalchemy.orm import Session

from app.config import settings
from app.services import (
    adaptive_scheduling_service, habit_service, project_service,
    productivity_insights_service, task_service, time_blocking_service,
    work_preferences_service as wps,
)
from app.services.calendar_service import get_events

CONFIRMED = "CONFIRMED DATA (from saved records)"
ESTIMATED = "ESTIMATE (deterministic calculation from saved estimates/preferences, not a guarantee)"


def _zone():
    return wps._zone()


def _day(value: str = "") -> date:
    return date.fromisoformat(value) if value else datetime.now(_zone()).date()


def _fmt_dt(value: datetime | None) -> str:
    return value.astimezone(_zone()).strftime("%a %Y-%m-%d %H:%M") if value else "none"


def _answer_productivity_question(db: Session, question: str, day: date | None = None) -> dict[str, Any]:
    """Deterministic answers grounded in saved tasks, calendar, projects and habits.

    Explicitly labels confirmed facts vs estimates/plans.
    """
    q = (question or "").lower().strip()
    today = day or datetime.now(_zone()).date()
    horizon = datetime.combine(today + timedelta(days=7), time.min, tzinfo=_zone())
    now = datetime.now(timezone.utc)
    tasks = task_service.get_tasks(db, include_completed=False)
    insights = productivity_insights_service.generate_insights(db, now=now)
    projects = project_service.list_project_summaries(db, now=now)
    prefs = wps.get_work_preferences(db)
    active_projects = [p for p in projects if p["status"] in {"active", "on_hold"}]
    overdue = [t for t in tasks if t.due_at and t.due_at < now]

    def focus_line(question_text: str, confirmed: list[str], estimates: list[str], limits: list[str] | None = None) -> dict[str, Any]:
        return {
            "question": question_text,
            "confirmed": confirmed,
            "estimates": estimates,
            "limits": limits or [],
            "basis": f"{CONFIRMED}; {ESTIMATED}",
        }

    # 1. What should I focus on today?
    if "focus on today" in q or "today's focus" in q or "what should i do today" in q:
        plan = time_blocking_service.build_time_blocks(db, today, days=1)
        block = plan["blocks"][0] if plan["blocks"] else None
        confirmed = [
            f"You have {len(tasks)} active task(s); {len(overdue)} are past their deadline.",
        ]
        estimates = []
        if block:
            estimates.append(
                f"Suggested first focus block: '{block['title']}' {block['start']} to {block['end']} "
                f"({block['estimated_minutes']} min estimated, reason: {block['reason']})."
            )
        else:
            estimates.append("No feasible focus block could be placed today with current constraints.")
        if plan["blocked_tasks"]:
            confirmed.append("Blocked by dependencies: " + "; ".join(b["reason"] for b in plan["blocked_tasks"]))
        return focus_line(question, confirmed, estimates, [u["reason"] for u in plan["unscheduled_tasks"]])

    # 2. Am I falling behind on any project?
    if "falling behind" in q and "project" in q:
        behind = [p for p in active_projects if p["is_overdue"] or p["overdue_tasks"] or p["blocked_tasks"]]
        confirmed = []
        for p in behind:
            parts = []
            if p["is_overdue"]:
                parts.append(f"project deadline {p['due_at']} has passed")
            if p["overdue_tasks"]:
                parts.append(f"{len(p['overdue_tasks'])} overdue task(s)")
            if p["blocked_tasks"]:
                parts.append(f"{len(p['blocked_tasks'])} blocked task(s)")
            confirmed.append(f"'{p['name']}': " + "; ".join(parts) + ".")
        if not behind:
            confirmed.append("No active project currently has a passed deadline, overdue task, or blocked task.")
        estimates = [f"'{p['name']}' progress {p['progress_percent']}% (mean task progress), {p['completion_percent']}% of tasks completed; {p['active_tasks']} active." for p in active_projects]
        return focus_line(question, confirmed, estimates)

    # 3. Which tasks should I complete this week?
    if "this week" in q and ("complete" in q or "tasks" in q):
        week_end = (today - timedelta(days=today.weekday())) + timedelta(days=7)
        due_week = sorted([t for t in tasks if t.due_at and t.due_at < horizon], key=lambda t: t.due_at)
        confirmed = [f"{len(due_week)} active task(s) have deadlines before {week_end.isoformat()}:"]
        confirmed += [f"- '{t.title}' due {_fmt_dt(t.due_at)} [{t.priority}]" for t in due_week[:12]]
        if not due_week:
            confirmed.append("- none with explicit deadlines this week")
        plan = time_blocking_service.build_time_blocks(db, today, days=max(1, (week_end - today).days))
        estimates = [f"Proposed order by deadline/priority/dependencies: " + ", ".join(f"'{b['title']}'" for b in plan["blocks"][:10]) + "."]
        estimates.append(f"Planned focus capacity uses working hours {prefs['work_start']}-{prefs['work_end']}, peak {prefs['productivity_peak']}.")
        return focus_line(question, confirmed, estimates, [u["reason"] for u in plan["unscheduled_tasks"]])

    # 4. Can I fit another task into tomorrow?
    if "fit another task" in q or ("tomorrow" in q and "fit" in q):
        tomorrow = today + timedelta(days=1)
        plan = time_blocking_service.build_time_blocks(db, tomorrow, days=1)
        work = wps.windows_for_day(db, tomorrow)["work_window"]
        used = sum((datetime.fromisoformat(b["end"]) - datetime.fromisoformat(b["start"])).total_seconds() // 60 for b in plan["blocks"])
        busy = [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in plan["blocks"]]
        longest = 0
        cursor = work[0] if work else None
        if cursor:
            while cursor + timedelta(minutes=15) <= work[1]:
                nxt = next(((s, e) for s, e in sorted(busy) if cursor < e and cursor + timedelta(minutes=15) > s), None)
                if nxt:
                    cursor = nxt[1]
                    continue
                span = 0
                probe = cursor
                while probe + timedelta(minutes=15) <= work[1] and not any(probe < e and probe + timedelta(minutes=15) > s for s, e in busy):
                    span += 15
                    probe += timedelta(minutes=15)
                longest = max(longest, span)
                cursor = probe
        confirmed = [f"Existing calendar events on tomorrow: {len([e for e in get_events(db, work[0], work[1])])}.", f"Proposed focus blocks already use {int(used)} minutes."]
        estimates = [f"Largest continuous free gap in preferred working hours: {longest} minutes (estimate, excludes breaks and newly added events)."]
        return focus_line(question, confirmed, estimates)

    # 5. Why did you prioritize this assignment?
    if "why" in q and ("priorit" in q or "order" in q):
        plan = time_blocking_service.build_time_blocks(db, today, days=1)
        confirmed = ["Order is deterministic: dependency readiness, deadline, priority, estimated duration, then energy and working-hour fit."]
        estimates = [f"- '{b['title']}': {b['reason']} (fit score {b['fit_score']}, {b['estimated_minutes']} min estimated)" for b in plan["blocks"][:8]]
        if plan["blocked_tasks"]:
            confirmed += ["- " + b["reason"] for b in plan["blocked_tasks"]]
        return focus_line(question, confirmed, estimates or ["No blocks were proposed."])

    # 6. What happens if I postpone this task?
    if "postpone" in q:
        mentioned = next((t for t in tasks if t.title.lower() in q), None)
        if mentioned is None:
            return focus_line(question, ["I could not identify the exact task by title in saved tasks."], [], ["Name the task precisely to simulate a postponement."])
        dependents = [t for t in tasks if t.depends_on_task_id == mentioned.id]
        confirmed = [f"'{mentioned.title}' status {mentioned.status}, priority {mentioned.priority}, due {_fmt_dt(mentioned.due_at)}, postponed {mentioned.postponed_count or 0} time(s) previously."]
        if dependents:
            confirmed.append("Tasks that depend on it and would remain blocked: " + ", ".join(f"'{d.title}'" for d in dependents) + ".")
        else:
            confirmed.append("No active task in the database depends on it directly.")
        if mentioned.project_id:
            proj = next((p for p in projects if p["id"] == mentioned.project_id), None)
            if proj:
                confirmed.append(f"It belongs to project '{proj['name']}' ({proj['completion_percent']}% of tasks completed).")
        estimates = ["A delay shifts its focus block later and may push lower-priority work past its deadline; this impact is an estimate until you approve a replan proposal."]
        return focus_line(question, confirmed, estimates)

    # 7. How much of my planned work did I actually complete?
    if "planned work" in q or ("how much" in q and "complete" in q):
        c = insights["completed_vs_planned"]
        e = insights["estimated_vs_actual"]
        confirmed = [
            f"{c['completed_in_window']} task(s) were marked completed between {insights['window_start']} and {insights['window_end']}.",
            f"{c['completed_with_focus_block']} of those had an approved focus block; {c['completed_without_focus_block']} did not.",
            f"{c['planned_focus_blocks']} approved focus block(s) are recorded in this window; {c['planned_tasks_still_open']} planned task(s) are still open.",
        ]
        estimates = [
            f"Completion share of planned tasks: {c['completion_rate_of_planned_tasks_percent']}% (null means no planned tasks in window).",
            f"Average estimated vs actual duration on completed tasks with both values: {e['average_estimated_minutes']} vs {e['average_actual_minutes']} minutes (sample {e['sample_size']}).",
        ]
        return focus_line(question, confirmed, estimates, insights["unrealistic_planning_signals"])

    # Default grounded overview
    return {
        "question": question,
        "confirmed": [
            f"{len(tasks)} active task(s), {len(overdue)} overdue, {len(active_projects)} active project(s).",
            "Signals: " + "; ".join(insights["unrealistic_planning_signals"][:3]),
        ],
        "estimates": [],
        "basis": f"{CONFIRMED}; {ESTIMATED}",
        "hint": "Ask about focus today, project delays, this week's tasks, tomorrow's capacity, prioritization reasons, postponing a task, or planned vs completed work.",
    }


def build_productivity_tools(db: Session):
    @tool
    def answer_productivity_question(question: str, day: str = "") -> str:
        """Answer a real-data productivity question (focus today, project behind, this week, tomorrow capacity, prioritization reason, postponement impact, planned vs completed). Confirmed facts and estimates are labeled separately."""
        try:
            return json.dumps({"ok": True, **_answer_productivity_question(db, question, _day(day) if day else None)}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def get_work_preferences() -> str:
        """Read persistent personal working preferences used by the planner."""
        return json.dumps({"ok": True, "preferences": wps.get_work_preferences(db)}, ensure_ascii=False)

    @tool
    def save_work_preferences(changes: dict) -> str:
        """Update persistent working preferences (work_start, work_end, study_start, study_end, workdays, max_continuous_minutes, break_frequency_minutes, break_duration_minutes, demanding_tasks_per_day, preferred_activity_days, productivity_peak). Explicit user request only."""
        try:
            return json.dumps({"ok": True, "preferences": wps.update_work_preferences(db, **changes)}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def propose_time_blocks(day: str = "", days: int = 1, project_id: int | None = None) -> str:
        """Propose realistic time blocks over 1-7 days from real tasks, events, dependencies and preferences. Does not write to the DB."""
        try:
            result = time_blocking_service.build_time_blocks(db, _day(day), days=max(1, min(int(days), 7)), project_id=project_id)
            return json.dumps({"ok": True, "proposal": result}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def detect_schedule_changes(day: str = "", horizon_days: int = 1) -> str:
        """Detect concrete schedule-changing signals from saved data (earlier deadlines, lost availability, overruns, postponements, preference changes)."""
        return json.dumps({"ok": True, "changes": adaptive_scheduling_service.detect_changes(db, _day(day), horizon_days=max(1, min(int(horizon_days), 7)))}, ensure_ascii=False)

    @tool
    def propose_adaptive_replan(day: str = "", horizon_days: int = 1, reason: str = "") -> str:
        """Create an approval-gated partial replan proposal. Does NOT modify calendar or tasks; preserves unaffected commitments and explains changes."""
        try:
            trigger = {"kind": "user_request", "detail": reason[:300]} if reason else None
            result = adaptive_scheduling_service.propose_replan(db, _day(day), horizon_days=max(1, min(int(horizon_days), 7)), trigger=trigger)
            return json.dumps({"ok": True, "proposal_id": result["proposal_id"], "explanation": result["explanation"], "status": result["status"]}, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def approve_adaptive_replan(proposal_id: int, user_confirmed: bool = False) -> str:
        """Apply a replan proposal ONLY after the user has explicitly approved it (user_confirmed=True). Re-checks conflicts before writing."""
        if not user_confirmed:
            return json.dumps({"ok": False, "error": "Explicit user approval is required before applying significant schedule changes."})
        try:
            result = adaptive_scheduling_service.approve_replan(db, proposal_id)
            return json.dumps({"ok": True, "status": result["status"], "created": len(result["created"]), "removed_event_ids": result["removed_event_ids"]})
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)})

    @tool
    def get_productivity_insights(weeks: int = 4) -> str:
        """Read deterministic productivity insights from real data (no score): planned vs completed, postponements, estimates vs actuals, workload, projects, habits, unrealistic planning signals."""
        return json.dumps({"ok": True, "insights": productivity_insights_service.generate_insights(db, weeks=max(1, min(int(weeks), 12)))}, ensure_ascii=False)

    @tool
    def get_project_summaries() -> str:
        """Read project progress, milestones, blocked tasks, tasks blocking progress, and dependencies."""
        return json.dumps({"ok": True, "projects": project_service.list_project_summaries(db)}, ensure_ascii=False)

    @tool
    def get_habit_summary(day: str = "") -> str:
        """Read habits/routines, completion streaks, missed dates and consistency."""
        return json.dumps({"ok": True, "summary": habit_service.habit_summary(db, on_date=_day(day) if day else None)}, ensure_ascii=False)

    return [
        answer_productivity_question, get_work_preferences, save_work_preferences,
        propose_time_blocks, detect_schedule_changes, propose_adaptive_replan,
        approve_adaptive_replan, get_productivity_insights, get_project_summaries,
        get_habit_summary,
    ]
