"""Phase 3 tests with fictional data: deterministic time blocking, adaptive replanning,
preferences, projects, habits, insights and grounded agent Q&A."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from app.agent.tools.productivity import _answer_productivity_question, build_productivity_tools
from app.config import settings
from app.database.models import ActivityLog, CalendarEvent, Task, UserPreference
from app.services import (
    adaptive_scheduling_service, calendar_service, habit_service, notification_service,
    planning_service, project_service, productivity_insights_service, task_service,
    time_blocking_service as tbs, work_preferences_service as wps,
)


def _zone():
    return wps._zone()


def _utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc)


def _local(dt: datetime) -> datetime:
    return dt.astimezone(_zone()) if dt.tzinfo else dt.replace(tzinfo=_zone())


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=_zone())


def _workday(ahead: int = 3) -> date:
    """A weekday `ahead` days from today so working hours are deterministic."""
    d = datetime.now(_zone()).date() + timedelta(days=ahead)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d


def _task(db, title: str, **kwargs) -> Task:
    return task_service.create_task(db, title, **kwargs)


def _event(db, title: str, start: datetime, end: datetime, **kwargs) -> CalendarEvent:
    return calendar_service.create_event(db, title, _utc(start), _utc(end), **kwargs)


def _focus(db, title: str, start: datetime, end: datetime) -> CalendarEvent:
    return _event(db, f"Focus: {title}", start, end, description=tbs.FOCUS_DESCRIPTION, is_flexible=True)


def _raw_event(db, title: str, start: datetime, end: datetime, **kwargs) -> CalendarEvent:
    """Insert an event without local conflict checks (e.g. a newly synced external meeting)."""
    row = CalendarEvent(
        title=title, start_at=_utc(start), end_at=_utc(end),
        source=kwargs.get("source", "local"),
        is_flexible=kwargs.get("is_flexible", False),
        description=kwargs.get("description"),
        source_provider=kwargs.get("source_provider"),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _shift_log_timestamps(db, day: date) -> None:
    """Place activity timestamps inside the fictional planning horizon."""
    target = _utc(_at(day - timedelta(days=1), 9, 0))
    for row in db.scalars(select(ActivityLog)).all():
        row.created_at = target
    db.commit()


def test_work_preferences_validation_and_legacy_sync(db):
    prefs = wps.get_work_preferences(db)
    assert prefs["is_customized"] is False
    assert prefs["work_start"] == "09:00" and prefs["work_end"] == "18:00"

    db.add(UserPreference(key="working_hours", value="08:00-16:00"))
    db.commit()
    assert wps.get_work_preferences(db)["work_start"] == "08:00"
    wps.apply_legacy_preference(db, "working_hours", "08:00-16:00")
    assert wps.get_work_preferences(db)["work_end"] == "16:00"

    updated = wps.update_work_preferences(
        db, work_start="10:00", work_end="17:00", productivity_peak="evening",
        max_continuous_minutes=45, break_frequency_minutes=30, break_duration_minutes=10,
        demanding_tasks_per_day=2, preferred_activity_days={"study": "0,2"},
    )
    assert updated["is_customized"] is True
    assert updated["productivity_peak"] == "evening"
    assert updated["workdays"] == "0,1,2,3,4"
    assert "study" in updated["preferred_activity_days"]
    assert db.scalars(select(ActivityLog).where(ActivityLog.action == "work_preferences.updated")).all()

    for bad in ({"work_start": "10:00", "work_end": "09:00"},
                {"productivity_peak": "night"}, {"workdays": "9"},
                {"max_continuous_minutes": 5}, {"unknown_field": 1}):
        try:
            wps.update_work_preferences(db, **bad)
            raise AssertionError(f"Expected ValueError for {bad}")
        except ValueError:
            pass


def test_preference_aware_peak_and_activity_days(db):
    day = _workday()
    deep = _task(db, "Deep analysis", estimated_minutes=90, priority="high", energy_level="high", category="work")
    _task(db, "Administrative form", estimated_minutes=60, priority="low", energy_level="low", category="admin")

    morning = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    deep_m = next(b for b in morning["blocks"] if b["task_id"] == deep.id)
    assert _local(datetime.fromisoformat(deep_m["start"])).hour < 12
    assert "peak window" in deep_m["reason"]

    wps.update_work_preferences(db, productivity_peak="evening", preferred_activity_days={"work": str(day.weekday())})
    evening = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    deep_e = next(b for b in evening["blocks"] if b["task_id"] == deep.id)
    assert _local(datetime.fromisoformat(deep_e["start"])).hour >= 16

    # Restrict 'work' category to a different weekday: the task no longer fits this day.
    other_day = (day.weekday() + 1) % 5
    wps.update_work_preferences(db, preferred_activity_days={"work": str(other_day)})
    blocked_day = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    assert all(b["task_id"] != deep.id for b in blocked_day["blocks"])
    assert any("preferred" in u["reason"] for u in blocked_day["unscheduled_tasks"])


def test_different_durations_and_breaks(db):
    day = _workday()
    wps.update_work_preferences(db, max_continuous_minutes=60, break_frequency_minutes=60, break_duration_minutes=15)
    _task(db, "Short email batch", estimated_minutes=30)
    _task(db, "Long report", estimated_minutes=95, priority="high")
    _task(db, "Review slides", estimated_minutes=45)

    plan = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    durations = sorted(b["estimated_minutes"] for b in plan["blocks"])
    assert durations == [30, 45, 95]
    assert any(b["kind"] == "break" for b in plan["breaks"])
    assert any(b["kind"] == "meal" for b in plan["breaks"])

    intervals = [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in plan["blocks"]]
    intervals += [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])) for b in plan["breaks"]]
    intervals.sort()
    for left, right in zip(intervals, intervals[1:]):
        assert left[1] <= right[0], "Blocks and breaks must not overlap"
    # Slots are aligned to the 15-minute planning grid.
    assert all((end - start) == tbs._duration_for(next(t for t in task_service.get_tasks(db, include_completed=True) if t.title == b["title"]))
               for b in plan["blocks"]
               for start, end in [(datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"]))])


def test_conflicting_deadlines_ordered_deterministically(db):
    day = _workday()
    early = _task(db, "Submit lab report", due_at=_utc(_at(day, 11, 0)), estimated_minutes=60, priority="medium")
    late_urgent = _task(db, "Client escalation", due_at=_utc(_at(day, 17, 0)), estimated_minutes=60, priority="urgent")

    plan = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    by_task = {b["task_id"]: b for b in plan["blocks"]}
    assert early.id in by_task and late_urgent.id in by_task
    assert datetime.fromisoformat(by_task[early.id]["end"]) <= _at(day, 11, 0)
    assert datetime.fromisoformat(by_task[early.id]["start"]) < datetime.fromisoformat(by_task[late_urgent.id]["start"])
    assert "deadline within 24h" in by_task[early.id]["reason"]


def test_fixed_vs_flexible_events_and_dependencies(db):
    day = _workday()
    fixed = _event(db, "Team standup", _at(day, 9, 0), _at(day, 10, 0), is_flexible=False)
    flexible = _event(db, "Lunch walk", _at(day, 14, 0), _at(day, 15, 0), is_flexible=True)
    draft = _task(db, "Draft thesis chapter", estimated_minutes=60, priority="high")
    review = _task(db, "Review thesis chapter", estimated_minutes=60, priority="high", depends_on_task_id=draft.id)

    plan = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    fixed_info = {e["title"]: e for e in plan["fixed_events"]}
    assert fixed_info["Team standup"]["is_fixed"] is True
    assert fixed_info["Lunch walk"]["is_fixed"] is False
    assert [b["id"] for b in plan["blocked_tasks"]] == [review.id]
    assert "Blocked by dependency" in plan["blocked_tasks"][0]["reason"]

    for block in plan["blocks"]:
        s, e = datetime.fromisoformat(block["start"]), datetime.fromisoformat(block["end"])
        assert not (s < _at(day, 10, 0) and e > _at(day, 9, 0)), "Fixed meeting must be respected"

    task_service.complete_task(db, draft.id)
    after = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    assert not after["blocked_tasks"]
    assert any(b["task_id"] == review.id for b in after["blocks"])


def test_unexpected_schedule_changes_detection(db):
    day = _workday()
    a = _task(db, "Task A", estimated_minutes=60)
    b = _task(db, "Task B", estimated_minutes=60)
    c = _task(db, "Task C", estimated_minutes=60)
    _focus(db, "Task A", _at(day, 9, 0), _at(day, 10, 0))
    _focus(db, "Task B", _at(day, 10, 0), _at(day, 11, 0))
    _focus(db, "Task C", _at(day, 11, 0), _at(day, 12, 0))

    # 1. Earlier deadline than its planned focus block.
    a.due_at = _utc(_at(day, 9, 30))
    # 2. New fixed meeting overlapping planned block.
    _raw_event(db, "Sudden meeting", _at(day, 9, 30), _at(day, 10, 30), is_flexible=False)
    # 3. Urgent task from email extraction.
    urgent = _task(db, "Urgent invoice", priority="urgent", estimated_minutes=30)
    urgent.created_at = _utc(_at(day - timedelta(days=1), 10, 0))
    # 4. Explicit postponement.
    task_service.postpone_task(db, c.id, new_due_at=_utc(_at(day + timedelta(days=2), 12, 0)), reason="Need more time")
    c.last_postponed_at = _utc(_at(day - timedelta(days=1), 11, 0))
    # 5. Preference change and cancelled meeting.
    wps.update_work_preferences(db, break_duration_minutes=20)
    meeting = _event(db, "Optional sync", _at(day, 16, 0), _at(day, 16, 30), is_flexible=False)
    calendar_service.delete_event(db, meeting.id)
    _shift_log_timestamps(db, day)
    db.commit()

    changes = adaptive_scheduling_service.detect_changes(db, day, horizon_days=1, now=_at(day, 8, 0))
    kinds = {c["kind"] for c in changes}
    assert {"deadline_moved_earlier", "lost_availability", "urgent_task_added",
            "postponement", "preferences_changed", "cancelled_meeting"}.issubset(kinds)
    assert any(c["task_id"] == a.id for c in changes if c["kind"] == "deadline_moved_earlier")
    assert any(c["event_title"] == "Sudden meeting" for c in changes if c["kind"] == "lost_availability")


def test_partial_replan_preserves_unaffected_and_requires_approval(db):
    day = _workday()
    a = _task(db, "Fix production bug", estimated_minutes=45, priority="high")
    b = _task(db, "Write documentation", estimated_minutes=60, priority="low")
    _focus(db, "Fix production bug", _at(day, 9, 0), _at(day, 10, 0))
    _focus(db, "Write documentation", _at(day, 10, 0), _at(day, 11, 0))
    b_event = db.scalars(select(CalendarEvent).where(CalendarEvent.title == "Focus: Write documentation")).one()

    # Only Task A's deadline moves earlier than its planned block (and its estimate is now 45 min).
    a.due_at = _utc(_at(day, 9, 45))
    db.commit()
    proposal = adaptive_scheduling_service.propose_replan(db, day, horizon_days=1, auto_detect=True)

    assert proposal["scope"] == "partial"
    assert any(p["event_id"] == b_event.id for p in proposal["preserved_focus_blocks"])
    assert proposal["explanation"]["what_changed"]
    assert proposal["explanation"]["why_new_order"]
    assert "affected_tasks" in proposal["explanation"]
    assert "cannot_fit" in proposal["explanation"]
    assert any(t["kind"] == "deadline_moved_earlier" for t in proposal["triggers"])

    # No writes before approval.
    a_event = db.scalars(select(CalendarEvent).where(CalendarEvent.title == "Focus: Fix production bug")).one()
    assert _local(a_event.start_at).hour == 9

    approved = adaptive_scheduling_service.approve_replan(db, proposal["proposal_id"])
    assert approved["status"] == "applied"
    assert db.get(CalendarEvent, b_event.id) is not None
    assert _local(db.get(CalendarEvent, b_event.id).start_at) == _at(day, 10, 0)
    # The moved/replaced block for Task A must exist and end before its earlier deadline.
    a_blocks = [e for e in db.scalars(select(CalendarEvent)).all() if e.title == "Focus: Fix production bug"]
    assert a_blocks
    assert _local(a_blocks[0].end_at) <= _at(day, 9, 45)
    assert adaptive_scheduling_service.load_proposal(db, proposal["proposal_id"])["status"] == "applied"
    try:
        adaptive_scheduling_service.approve_replan(db, proposal["proposal_id"])
        raise AssertionError("A second approval should fail")
    except ValueError:
        pass


def test_replan_approval_revalidates_live_conflicts(db):
    day = _workday()
    t = _task(db, "Schedule a call", estimated_minutes=60, priority="urgent")
    proposal = adaptive_scheduling_service.propose_replan(
        db, day, horizon_days=1, auto_detect=False,
        trigger={"kind": "user_request", "detail": "Fit urgent call"},
    )
    assert len(proposal["additions"]) == 1
    slot = proposal["additions"][0]
    # A fixed meeting appears before the user approves.
    _raw_event(db, "New fixed meeting", datetime.fromisoformat(slot["start"]), datetime.fromisoformat(slot["end"]), is_flexible=False)
    try:
        adaptive_scheduling_service.approve_replan(db, proposal["proposal_id"])
        raise AssertionError("Approval must re-check conflicts")
    except ValueError as exc:
        assert "conflicts" in str(exc).lower()
    assert adaptive_scheduling_service.load_proposal(db, proposal["proposal_id"])["status"] == "pending"
    assert not [e for e in db.scalars(select(CalendarEvent)).all() if e.title == f"Focus: {t.title}"]


def test_preference_change_rebuilds_schedule(db):
    day = _workday()
    _task(db, "Morning assignment", estimated_minutes=60, priority="high")
    proposal = adaptive_scheduling_service.propose_replan(
        db, day, horizon_days=1, auto_detect=False,
        trigger={"kind": "preferences_changed", "detail": "Working hours moved to afternoon"},
    )
    assert proposal["scope"] == "full"
    wps.update_work_preferences(db, work_start="14:00", work_end="17:00")
    _shift_log_timestamps(db, day)
    changes = adaptive_scheduling_service.detect_changes(db, day, horizon_days=1)
    assert any(c["kind"] == "preferences_changed" for c in changes)
    rebuilt = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    assert all(_local(datetime.fromisoformat(b["start"])).hour >= 14 for b in rebuilt["blocks"])


def test_no_feasible_schedule(db):
    day = _workday()
    wps.update_work_preferences(db, work_start="09:00", work_end="10:00", workdays=str(day.weekday()))
    _task(db, "Impossible 4 hour workshop", estimated_minutes=240, priority="urgent")
    plan = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    assert plan["feasible"] is False
    assert plan["blocks"] == []
    assert len(plan["unscheduled_tasks"]) == 1
    assert "No feasible slot" in plan["unscheduled_tasks"][0]["reason"]

    # No working days at all also fails explicitly rather than placing randomly.
    db.get(wps.WorkPreference, 1).workdays = ""
    db.commit()
    empty = tbs.build_time_blocks(db, day, days=1, now=_at(day, 8, 0))
    assert empty["feasible"] is False and empty["blocks"] == []
    assert all(not w["is_workday"] for w in empty["work_windows"])


def test_recurring_habits_streaks_missed_and_calendar_option(db):
    day = _workday()
    daily = habit_service.create_habit(db, "Morning journal", schedule_type="daily", time_of_day="07:30",
                                       duration_minutes=15, show_on_calendar=True, reminder_enabled=True)
    weekly = habit_service.create_habit(db, "Weekly review", schedule_type="weekly",
                                        schedule_days=str(day.weekday()), time_of_day="17:00", duration_minutes=30)
    custom = habit_service.create_habit(db, "Stretch every 2 days", schedule_type="custom",
                                        schedule_days="every:2", duration_minutes=10)
    routine = habit_service.create_habit(db, "Evening wind-down", schedule_type="evening_routine",
                                         time_of_day="21:00", duration_minutes=20)

    for offset in range(3, 0, -1):
        habit_service.complete_habit(db, daily.id, on_date=day - timedelta(days=offset))
    habit_service.complete_habit(db, weekly.id, on_date=day)

    status = habit_service.habit_status(db, daily.id, on_date=day)
    assert status["streak"] == 3  # today scheduled but not yet done: streak counted through yesterday
    assert status["scheduled_today"] is True and status["completed_today"] is False
    assert day.isoformat() in status["missed_dates"][:1] or status["missed_dates"]

    occurrences = habit_service.occurrences_for_range(db, day, days=1)
    expected = {daily.id, weekly.id, routine.id}
    if habit_service.scheduled_on(custom, day):
        expected.add(custom.id)
    assert {o["habit_id"] for o in occurrences} == expected
    cal = [o for o in occurrences if o["habit_id"] == daily.id][0]
    assert cal["on_calendar"] is True and cal["start"] == _at(day, 7, 30).isoformat()
    assert [o for o in occurrences if o["habit_id"] == weekly.id][0]["on_calendar"] is False

    # Habits are separate from ordinary tasks.
    assert all(t.title not in {"Morning journal", "Weekly review", "Evening wind-down"}
               for t in task_service.get_tasks(db, include_completed=True))
    assert custom.schedule_days == "every:2"
    assert habit_service.habit_summary(db, on_date=day)["due_today"] == len(expected)


def test_habit_reminders_deterministic_and_opt_in(db):
    day = _workday()
    habit = habit_service.create_habit(db, "Take medication", schedule_type="daily",
                                       time_of_day="08:00", duration_minutes=5, reminder_enabled=True)
    no_reminder = habit_service.create_habit(db, "Read a page", schedule_type="daily",
                                             time_of_day="21:00", duration_minutes=10, reminder_enabled=False)
    notification_service.set_preference(db, "notifications_enabled", "true")
    notification_service.set_preference(db, "notification_email_to", "test@example.com")
    notification_service.set_preference(db, "habit_reminders_enabled", "false")

    reminder_rows = lambda: [r for r in notification_service.list_history(db) if r["kind"] == "habit_reminder"]
    notification_service.check_and_enqueue(db, now=_utc(_at(day, 8, 5)))
    assert reminder_rows() == []
    notification_service.set_preference(db, "habit_reminders_enabled", "true")
    notification_service.check_and_enqueue(db, now=_utc(_at(day, 8, 5)))
    rows = reminder_rows()
    assert len(rows) == 1 and "Take medication" in rows[0]["subject"]
    assert not any("Read a page" in r["subject"] for r in rows)
    # Dedupe: calling again does not create a second reminder.
    notification_service.check_and_enqueue(db, now=_utc(_at(day, 8, 10)))
    assert len(reminder_rows()) == 1


def test_project_progress_milestones_blocking_and_deletion(db):
    now = _utc(_at(_workday(), 12, 0))
    project = project_service.create_project(db, "Thesis", description="Research deliverable", due_at=now + timedelta(days=14))
    t1 = _task(db, "Collect data", project_id=project.id, estimated_minutes=90, progress=100,
               actual_minutes=120, category="research")
    task_service.complete_task(db, t1.id)
    t2 = _task(db, "Analyze results", project_id=project.id, estimated_minutes=60, progress=50,
               depends_on_task_id=t1.id, category="research")
    t3 = _task(db, "Write conclusion", project_id=project.id, estimated_minutes=45, progress=0,
               depends_on_task_id=t2.id, category="writing")
    external = _task(db, "Advisor approval", estimated_minutes=15)
    t4 = _task(db, "Apply advisor feedback", project_id=project.id, estimated_minutes=30, progress=0,
               depends_on_task_id=external.id, category="writing")
    milestone = project_service.create_milestone(db, project.id, "Draft complete", due_at=now + timedelta(days=7))
    project_service.complete_milestone(db, milestone.id, completed=True)

    summary = project_service.project_summary(db, project.id, now=now)
    assert summary["task_count"] == 4 and summary["completed_tasks"] == 1
    assert summary["progress_percent"] == 38  # mean(100, 50, 0, 0)
    assert summary["completion_percent"] == 25
    assert summary["milestones_completed"] == 1
    assert "progress_basis" in summary and "productivity score" in summary["progress_basis"]
    assert any(b["task_id"] == t2.id and t3.title in b["reason"] for b in summary["blocking_tasks"])
    assert any(x["task_id"] == t4.id and x["is_within_project"] is False for x in summary["external_prerequisites"])
    assert {b["id"] for b in summary["blocked_tasks"]} == {t3.id, t4.id}

    project_service.delete_project(db, project.id)
    assert db.get(Task, t2.id).project_id is None
    assert db.get(Task, t3.id) is not None


def test_insights_estimated_vs_actual_and_no_score(db):
    now = datetime.now(timezone.utc)
    day = now.astimezone(_zone()).date()
    p = project_service.create_project(db, "Coursework")
    done1 = _task(db, "Essay draft", estimated_minutes=60, actual_minutes=90, category="writing",
                  progress=100, project_id=p.id, priority="high")
    done2 = _task(db, "Problem set", estimated_minutes=45, actual_minutes=45, category="study", progress=100)
    for t in (done1, done2):
        task_service.complete_task(db, t.id)
    _task(db, "Postponed reading", estimated_minutes=30, due_at=_utc(_at(day + timedelta(days=2), 17, 0)))
    postponed = _task(db, "Delayed quiz prep", estimated_minutes=40)
    task_service.postpone_task(db, postponed.id, new_due_at=_utc(_at(day + timedelta(days=3), 17, 0)))
    habit_service.create_habit(db, "Daily practice", schedule_type="daily", duration_minutes=20)
    habit_service.complete_habit(db, 1, on_date=day)

    _focus(db, "Essay draft", _at(day, 9, 0), _at(day, 10, 0))

    ins = productivity_insights_service.generate_insights(db, now=now)
    c, ev = ins["completed_vs_planned"], ins["estimated_vs_actual"]
    assert c["completed_in_window"] == 2
    assert c["completed_with_focus_block"] == 1
    assert c["completed_without_focus_block"] == 1
    assert ev["sample_size"] == 2
    assert ev["average_estimated_minutes"] == 52.5
    assert ev["average_actual_minutes"] == 67.5
    assert any(o["title"] == "Essay draft" for o in ev["overruns"])
    assert ins["postponed_tasks"]["count"] == 1
    assert ins["postponed_tasks"]["total_postponements"] == 1
    assert ins["habit_consistency"]["completed_today"] == 1
    assert ins["project_progress"][0]["name"] == "Coursework"
    assert ins["weekly_workload"]["planned_focus_minutes_by_day"][day.isoformat()] == 60
    assert ins["time_allocation_by_category"]["planned_focus_minutes"]["writing"] == 60
    assert ins["completion_time"]["sample_size"] == 2
    assert any("more than 25% longer" in s for s in ins["unrealistic_planning_signals"])
    assert "score" not in ins
    assert "No productivity score" in ins["note"]


def test_agent_productivity_questions_seven_scenarios(db):
    day = _workday()
    project = project_service.create_project(db, "Exam prep", due_at=_utc(_at(day, 18, 0)))
    t1 = _task(db, "Practice problems", estimated_minutes=90, priority="high", energy_level="high",
               due_at=_utc(_at(day, 12, 0)), project_id=project.id)
    _task(db, "Summary notes", estimated_minutes=45, depends_on_task_id=t1.id, project_id=project.id)
    habit_service.create_habit(db, "Review flashcards", schedule_type="daily", duration_minutes=15)

    questions = [
        "What should I focus on today?",
        "Am I falling behind on any project?",
        "Which tasks should I complete this week?",
        "Can I fit another task into tomorrow?",
        "Why did you prioritize this assignment?",
        "What happens if I postpone Practice problems?",
        "How much of my planned work did I actually complete?",
    ]
    for q in questions:
        result = _answer_productivity_question(db, q, day=day)
        assert result["confirmed"], f"No confirmed facts for: {q}"
        assert "CONFIRMED DATA" in result["basis"]
        assert "ESTIMATE" in result["basis"]
        assert isinstance(result["estimates"], list)

    postpone_answer = _answer_productivity_question(db, questions[5], day=day)
    assert any("Summary notes" in line for line in postpone_answer["confirmed"])
    assert any("Exam prep" in line for line in postpone_answer["confirmed"])


def test_agent_replan_tool_approval_gate(db):
    day = _workday()
    _task(db, "Urgent tax form", estimated_minutes=60, priority="urgent")
    tools = {t.name: t for t in build_productivity_tools(db)}
    proposal = json.loads(tools["propose_adaptive_replan"].invoke({"day": day.isoformat(), "horizon_days": 1, "reason": "New urgent task"}))
    assert proposal["ok"] is True
    pid = proposal["proposal_id"]

    denied = json.loads(tools["approve_adaptive_replan"].invoke({"proposal_id": pid, "user_confirmed": False}))
    assert denied["ok"] is False and "approval" in denied["error"].lower()
    assert adaptive_scheduling_service.load_proposal(db, pid)["status"] == "pending"

    approved = json.loads(tools["approve_adaptive_replan"].invoke({"proposal_id": pid, "user_confirmed": True}))
    assert approved["ok"] is True and approved["status"] == "applied"
    assert any("Focus: Urgent tax form" == e.title for e in db.scalars(select(CalendarEvent)).all())


def test_daily_plan_delegates_and_approval_gated_writes(db):
    day = _workday()
    _task(db, "Prepare workshop", estimated_minutes=60, priority="high")
    proposal = planning_service.daily_plan(db, day)
    # Legacy keys preserved + Phase 3 fields present.
    for key in ("day", "work_hours", "suggested_tasks", "unscheduled_tasks", "proposed_edits", "explanation"):
        assert key in proposal
    assert "breaks" in proposal and "habit_occurrences" in proposal
    assert len(proposal["suggested_tasks"]) == 1
    assert not [e for e in db.scalars(select(CalendarEvent)).all() if e.description == tbs.FOCUS_DESCRIPTION]

    created = planning_service.approve_daily_plan(db, day)
    assert len(created) == 1
    assert created[0].title.startswith("Focus: ")
    again = planning_service.approve_daily_plan(db, day)
    assert again == []  # duplicate protection


def test_multi_day_horizon_respects_workdays(db):
    day = _workday()
    wps.update_work_preferences(db, workdays=f"{day.weekday()}")
    _task(db, "One-day task", estimated_minutes=240)
    _task(db, "Second-day task", estimated_minutes=240)
    plan = tbs.build_time_blocks(db, day, days=3, now=_at(day, 8, 0))
    assert len(plan["work_windows"]) == 3
    assert sum(1 for w in plan["work_windows"] if w["is_workday"]) == 1
    assert all(b["day"] == day.isoformat() for b in plan["blocks"])
    assert len(plan["unscheduled_tasks"]) == 1
