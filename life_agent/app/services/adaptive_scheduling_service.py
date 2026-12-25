"""Adaptive replanning: deterministic change detection and approval-gated partial replans.

Proposals never modify calendar events or tasks. Only approve_replan() writes, and it
re-validates every change against the live calendar before committing.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import ActivityLog, CalendarEvent, ReplanProposal, Task, utcnow
from app.services import calendar_service, time_blocking_service as tbs, work_preferences_service as wps

FOCUS_DESCRIPTION = tbs.FOCUS_DESCRIPTION


def _zone():
    return wps._zone()


def _local(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_zone())
    return value.astimezone(_zone())


def _day(value: date | str | None) -> date:
    return tbs._parse_day(value)


def _range(day: date, horizon_days: int) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=_zone())
    end = datetime.combine(day + timedelta(days=max(1, min(int(horizon_days), 7))), time.min, tzinfo=_zone())
    return start, end


def focus_blocks(db: Session, day: date | str | None = None, horizon_days: int = 1) -> list[CalendarEvent]:
    start, end = _range(_day(day), horizon_days)
    rows = db.scalars(select(CalendarEvent).where(CalendarEvent.start_at >= start, CalendarEvent.start_at < end).order_by(CalendarEvent.start_at)).all()
    return [e for e in rows if e.description == FOCUS_DESCRIPTION or e.title.startswith("Focus: ")]


def _task_id_for_block(event: CalendarEvent, tasks_by_title: dict[str, Task]) -> int | None:
    if event.description == FOCUS_DESCRIPTION and event.title.startswith("Focus: "):
        task = tasks_by_title.get(event.title[len("Focus: "):])
        if task:
            return task.id
    return None


def _block_dicts(events: list[CalendarEvent], tasks_by_title: dict[str, Task]) -> list[dict[str, Any]]:
    return [
        {
            "event_id": e.id,
            "task_id": _task_id_for_block(e, tasks_by_title),
            "title": e.title,
            "start": _local(e.start_at).isoformat(),
            "end": _local(e.end_at).isoformat(),
            "is_flexible": bool(e.is_flexible),
            "source": e.source,
        }
        for e in events
    ]


def detect_changes(
    db: Session,
    day: date | str | None = None,
    *,
    horizon_days: int = 1,
    baseline: dict | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Detect concrete schedule-changing signals from stored data. No LLM, no writes."""
    day = _day(day)
    start, end = _range(day, horizon_days)
    now = now or datetime.now(timezone.utc)
    triggers: list[dict[str, Any]] = []
    blocks = focus_blocks(db, day, horizon_days)
    tasks = list(db.scalars(select(Task)).all())
    tasks_by_id = {t.id: t for t in tasks}
    tasks_by_title = {t.title: t for t in tasks}
    current_blocks = _block_dicts(blocks, tasks_by_title)

    by_task: dict[int, dict] = {}
    for b in current_blocks:
        if b["task_id"] is not None:
            by_task[b["task_id"]] = b

    # 1. Earlier deadlines: due before planned focus block finishes or before now.
    for task in tasks:
        if task.status in {"completed", "cancelled"} or not task.due_at:
            continue
        due = _local(task.due_at)
        if not (start <= due < end + timedelta(days=1)):
            continue
        planned = by_task.get(task.id)
        if planned and _local(datetime.fromisoformat(planned["end"])) > due:
            triggers.append({
                "kind": "deadline_moved_earlier",
                "severity": "high",
                "task_id": task.id,
                "task_title": task.title,
                "due_at": task.due_at.isoformat(),
                "affected_event_ids": [planned["event_id"]],
                "affected_task_ids": [task.id],
                "detail": f"'{task.title}' is due at {due.isoformat()}, before its planned block ends at {planned['end']}.",
            })
        elif not planned and due < now + timedelta(days=horizon_days):
            triggers.append({
                "kind": "deadline_without_block",
                "severity": "high",
                "task_id": task.id,
                "task_title": task.title,
                "due_at": task.due_at.isoformat(),
                "affected_task_ids": [task.id],
                "detail": f"'{task.title}' is due soon but has no focus block in the planning horizon.",
            })

    # 2. Lost availability: non-focus fixed event overlapping a planned focus block.
    events = calendar_service.get_events(db, start, end)
    focus_ids = {b["event_id"] for b in current_blocks}
    for event in events:
        if event.id in focus_ids or (event.is_flexible and event.source == "local"):
            continue
        for b in current_blocks:
            if tbs._overlaps(_local(event.start_at), _local(event.end_at), _local(datetime.fromisoformat(b["start"])), _local(datetime.fromisoformat(b["end"]))):
                triggers.append({
                    "kind": "lost_availability",
                    "severity": "high",
                    "event_id": event.id,
                    "event_title": event.title,
                    "affected_event_ids": [b["event_id"]],
                    "affected_task_ids": [b["task_id"]] if b["task_id"] else [],
                    "detail": f"Fixed event '{event.title}' now overlaps planned block '{b['title']}'.",
                })

    # 3. Overrun: recorded actual time exceeds estimate.
    for task in tasks:
        if task.status in {"completed", "cancelled"} or not task.actual_minutes or not task.estimated_minutes:
            continue
        if task.actual_minutes > task.estimated_minutes:
            triggers.append({
                "kind": "task_overrun",
                "severity": "medium",
                "task_id": task.id,
                "task_title": task.title,
                "estimated_minutes": task.estimated_minutes,
                "actual_minutes": task.actual_minutes,
                "affected_event_ids": [by_task[task.id]["event_id"]] if task.id in by_task else [],
                "affected_task_ids": [task.id],
                "detail": f"'{task.title}' took {task.actual_minutes} min vs {task.estimated_minutes} min estimated; future estimates may be unrealistic.",
            })

    # 4. Postponements recorded via task_service.postpone_task.
    for task in tasks:
        if task.status in {"completed", "cancelled"} or not (task.postponed_count or 0):
            continue
        if task.last_postponed_at and _local(task.last_postponed_at) >= start - timedelta(days=1):
            triggers.append({
                "kind": "postponement",
                "severity": "medium",
                "task_id": task.id,
                "task_title": task.title,
                "postponed_count": int(task.postponed_count),
                "affected_event_ids": [by_task[task.id]["event_id"]] if task.id in by_task else [],
                "affected_task_ids": [task.id],
                "detail": f"'{task.title}' was postponed {task.postponed_count} time(s).",
            })

    # 5. Cancelled meetings / freed availability from activity log or baseline fixed events.
    deleted = db.scalars(
        select(ActivityLog).where(
            ActivityLog.action == "event.deleted",
            ActivityLog.created_at >= start - timedelta(days=1),
        )
    ).all()
    for row in deleted:
        triggers.append({
            "kind": "cancelled_meeting",
            "severity": "low",
            "detail": f"Calendar event removed: {row.detail}. Availability may have opened up.",
            "affected_task_ids": [],
        })
    if baseline and baseline.get("fixed_events"):
        live_titles = {e.title for e in events}
        for item in baseline["fixed_events"]:
            if item.get("title") and item["title"] not in live_titles:
                triggers.append({
                    "kind": "cancelled_meeting",
                    "severity": "low",
                    "detail": f"Previously fixed commitment '{item['title']}' is no longer on the calendar.",
                    "affected_task_ids": [],
                })

    # 6. New urgent tasks (e.g. from urgent email extraction).
    for task in tasks:
        if task.priority == "urgent" and task.status in {"pending", "in_progress"} and task.created_at and _local(task.created_at) >= start - timedelta(days=1):
            if task.id not in by_task:
                triggers.append({
                    "kind": "urgent_task_added",
                    "severity": "high",
                    "task_id": task.id,
                    "task_title": task.title,
                    "affected_task_ids": [task.id],
                    "detail": f"Urgent task '{task.title}' needs a slot.",
                })

    # 7. Working preference changes.
    pref_logs = db.scalars(
        select(ActivityLog).where(
            ActivityLog.action == "work_preferences.updated",
            ActivityLog.created_at >= start - timedelta(days=1),
        )
    ).all()
    for row in pref_logs:
        triggers.append({
            "kind": "preferences_changed",
            "severity": "medium",
            "detail": f"Working preferences changed ({row.detail}); schedule should be rebuilt around the new constraints.",
            "affected_task_ids": [],
        })
    return triggers


def propose_replan(
    db: Session,
    day: date | str | None = None,
    *,
    horizon_days: int = 1,
    trigger: dict[str, Any] | None = None,
    auto_detect: bool = True,
    affected_task_ids: list[int] | None = None,
    affected_event_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Build and store an approval-gated partial replan proposal. Never writes calendar/tasks."""
    day = _day(day)
    horizon_days = max(1, min(int(horizon_days or 1), 7))
    detected = detect_changes(db, day, horizon_days=horizon_days) if auto_detect else []
    if trigger:
        detected.append({**trigger, "severity": trigger.get("severity", "high")})
    if affected_task_ids or affected_event_ids:
        detected.append({
            "kind": "manual_scope",
            "severity": "medium",
            "affected_task_ids": [int(i) for i in (affected_task_ids or [])],
            "affected_event_ids": [int(i) for i in (affected_event_ids or [])],
            "detail": "Explicitly requested scope for replanning.",
        })
    # Deduplicate by kind + ids + detail
    seen = set()
    triggers = []
    for item in detected:
        key = (item.get("kind"), str(item.get("task_id")), str(item.get("event_id")), item.get("detail"))
        if key not in seen:
            seen.add(key)
            triggers.append(item)

    all_tasks = list(db.scalars(select(Task)).all())
    tasks_by_title = {t.title: t for t in all_tasks}
    previous = _block_dicts(focus_blocks(db, day, horizon_days), tasks_by_title)
    affected_events = {int(i) for t in triggers for i in t.get("affected_event_ids", [])}
    affected_tasks = {int(i) for t in triggers for i in t.get("affected_task_ids", []) if i is not None}
    preference_changed = any(t.get("kind") == "preferences_changed" for t in triggers)
    broad_change = bool(trigger and trigger.get("broad")) or preference_changed

    preserved = []
    to_replace = []
    for block in previous:
        is_affected = block["event_id"] in affected_events or (block["task_id"] is not None and block["task_id"] in affected_tasks) or broad_change
        if is_affected:
            to_replace.append(block)
        else:
            preserved.append(block)

    extra_busy = []
    for t in triggers:
        if t.get("kind") == "lost_availability" and t.get("start") and t.get("end"):
            extra_busy.append({"start": t["start"], "end": t["end"], "title": t.get("event_title")})
        if isinstance(t.get("extra_busy"), list):
            extra_busy.extend(t["extra_busy"])

    # Preserved commitments stay pinned; ignore other focus blocks so affected ones can be rebuilt.
    schedule = tbs.build_time_blocks(
        db, day, days=horizon_days,
        include_habits=True,
        ignore_focus_blocks=True,
        exclude_task_ids=[b["task_id"] for b in preserved if b["task_id"] is not None],
        pinned_blocks=[{"start": b["start"], "end": b["end"], "title": b["title"], "event_id": b["event_id"]} for b in preserved],
        extra_busy=extra_busy,
    )

    previous_by_task = {b["task_id"]: b for b in previous if b["task_id"] is not None}
    new_by_task = {b["task_id"]: b for b in schedule["blocks"] if b["task_id"] is not None}
    preserved_by_task = {b["task_id"]: b for b in preserved if b["task_id"] is not None}

    removed = [b for b in to_replace if b["task_id"] not in new_by_task or b["task_id"] in preserved_by_task]
    # If the same task got a new time, represent as a move rather than remove+add.
    moves = []
    additions = []
    for b in schedule["blocks"]:
        tid = b["task_id"]
        old = previous_by_task.get(tid)
        if old and old["event_id"] not in {r["event_id"] for r in removed}:
            if old["start"] != b["start"] or old["end"] != b["end"]:
                moves.append({"event_id": old["event_id"], "event_title": old["title"], "task_id": tid, "title": b["title"], "from_start": old["start"], "from_end": old["end"], "to_start": b["start"], "to_end": b["end"], "reason": b["reason"]})
            continue
        if tid in preserved_by_task:
            continue
        additions.append(b)

    # Task ids affected by additions/moves/removals or by explicit triggers.
    moved_ids = {m["task_id"] for m in moves if m["task_id"] is not None}
    added_ids = {a["task_id"] for a in additions if a["task_id"] is not None}
    removed_ids = {b["task_id"] for b in removed if b["task_id"] is not None} - moved_ids - added_ids
    touched = set(affected_tasks) | moved_ids | added_ids | removed_ids
    titles_by_id = {t.id: t.title for t in all_tasks}
    affected_task_details = [
        {
            "id": tid,
            "title": titles_by_id.get(tid, f"Task #{tid}"),
            "change": "moved" if tid in moved_ids else ("added" if tid in added_ids else "removed" if tid in removed_ids else "impacted"),
        }
        for tid in sorted(touched)
    ]

    what_changed = []
    for t in triggers:
        what_changed.append(t.get("detail") or t.get("kind"))
    if moves:
        what_changed.append(f"{len(moves)} existing focus block(s) moved.")
    if additions:
        what_changed.append(f"{len(additions)} new focus block(s) proposed.")
    if removed:
        what_changed.append(f"{len(removed)} focus block(s) removed or replaced.")
    what_changed.append(f"{len(preserved)} unaffected focus block(s) preserved unchanged.")

    why = ["Ordering follows dependency level, deadline, priority, estimated duration, energy/peak windows, break limits and fixed commitments."]
    if moves or additions:
        examples = (moves[0]["reason"] if moves else additions[0]["reason"])
        why.append(f"Primary placement reason: {examples}.")
    if triggers:
        why.append("Replan was triggered by: " + "; ".join(sorted({t.get("kind", "unknown") for t in triggers})) + ".")

    cannot_fit = list(schedule["unscheduled_tasks"]) + list(schedule["blocked_tasks"])
    explanation = {
        "what_changed": what_changed,
        "affected_tasks": affected_task_details,
        "why_new_order": why,
        "cannot_fit": cannot_fit,
        "summary": " ".join(what_changed[:2]) + f" {len(cannot_fit)} item(s) could not fit or are blocked.",
    }

    proposal = {
        "day": day.isoformat(),
        "horizon_days": horizon_days,
        "triggers": triggers,
        "scope": "partial" if not broad_change else "full",
        "preserved_focus_blocks": preserved,
        "removed_focus_blocks": removed,
        "moves": moves,
        "additions": additions,
        "breaks": schedule["breaks"],
        "conflicts": schedule["conflicts"],
        "fixed_events": schedule["fixed_events"],
        "habit_occurrences": schedule["habit_occurrences"],
        "work_windows": schedule["work_windows"],
        "preferences_used": schedule["preferences_used"],
        "explanation": explanation,
        "feasible": not cannot_fit and not schedule["conflicts"],
        "basis": "Deterministic comparison against stored calendar/tasks/preferences; no LLM math. Changes require approval before any writes.",
    }
    row = ReplanProposal(
        day=day.isoformat(),
        horizon_days=horizon_days,
        trigger_json=json.dumps(triggers, ensure_ascii=False),
        proposal_json=json.dumps(proposal, ensure_ascii=False),
        status="pending",
    )
    db.add(row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return {"proposal_id": row.id, "status": row.status, **proposal}


def get_proposal(db: Session, proposal_id: int) -> ReplanProposal:
    row = db.get(ReplanProposal, proposal_id)
    if row is None:
        raise ValueError("Replan proposal not found.")
    return row


def load_proposal(db: Session, proposal_id: int) -> dict[str, Any]:
    row = get_proposal(db, proposal_id)
    return {
        "proposal_id": row.id,
        "status": row.status,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "applied_at": row.applied_at.isoformat() if row.applied_at else None,
        **json.loads(row.proposal_json or "{}"),
    }


def list_proposals(db: Session, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    query = select(ReplanProposal).order_by(ReplanProposal.created_at.desc()).limit(max(1, min(int(limit), 200)))
    if status:
        query = query.where(ReplanProposal.status == status)
    rows = db.scalars(query).all()
    return [{"proposal_id": r.id, "day": r.day, "status": r.status, "created_at": r.created_at.isoformat() if r.created_at else None, "triggers": json.loads(r.trigger_json or "[]")} for r in rows]


def approve_replan(db: Session, proposal_id: int) -> dict[str, Any]:
    """Apply an approved proposal atomically after re-checking live calendar conflicts."""
    row = get_proposal(db, proposal_id)
    if row.status != "pending":
        raise ValueError(f"Replan proposal {proposal_id} is already {row.status}.")
    data = json.loads(row.proposal_json or "{}")
    removed = data.get("removed_focus_blocks", [])
    additions = data.get("additions", [])
    moved = data.get("moves", [])
    to_delete_ids = {int(b["event_id"]) for b in removed if b.get("event_id") is not None}
    to_delete_ids.update(int(m["event_id"]) for m in moved if m.get("event_id") is not None)
    created: list[CalendarEvent] = []
    try:
        for event_id in sorted(to_delete_ids):
            event = db.get(CalendarEvent, event_id)
            if event is None:
                continue
            if event.source != "local":
                raise ValueError(f"'{event.title}' is externally managed and cannot be modified locally.")
            db.delete(event)
        db.flush()
        to_create = list(additions) + [
            {
                "title": m.get("title"),
                "event_title": m.get("event_title"),
                "start": m["to_start"],
                "end": m["to_end"],
            }
            for m in moved
        ]
        for block in to_create:
            start_at = datetime.fromisoformat(block["start"])
            end_at = datetime.fromisoformat(block["end"])
            if calendar_service.find_conflicts(db, start_at, end_at):
                raise ValueError(f"Approved block '{block['title']}' now conflicts with the calendar; regenerate the replan.")
            event = CalendarEvent(
                title=block.get("event_title") or f"Focus: {block['title']}",
                description=FOCUS_DESCRIPTION,
                start_at=start_at.astimezone(timezone.utc),
                end_at=end_at.astimezone(timezone.utc),
                source="local",
                is_flexible=True,
                is_dirty=False,
            )
            db.add(event)
            created.append(event)
        db.flush()
        for event in created:
            db.add(ActivityLog(action="event.created", entity_type="event", entity_id=str(event.id), detail=event.title))
            from app.services import sync_queue
            sync_queue.enqueue(db, "create", event=event)
        db.add(ActivityLog(action="replan.applied", entity_type="replan_proposal", entity_id=str(row.id), detail=f"{len(created)} block(s) created, {len(to_delete_ids)} removed/moved"))
        row.status = "applied"
        row.applied_at = utcnow()
        db.commit()
    except Exception:
        db.rollback()
        raise
    for event in created:
        db.refresh(event)
    return {"proposal_id": row.id, "status": "applied", "created": created, "removed_event_ids": sorted(to_delete_ids), "moves": moved}


def reject_replan(db: Session, proposal_id: int) -> dict[str, Any]:
    row = get_proposal(db, proposal_id)
    if row.status != "pending":
        raise ValueError(f"Replan proposal {proposal_id} is already {row.status}.")
    row.status = "rejected"
    db.add(ActivityLog(action="replan.rejected", entity_type="replan_proposal", entity_id=str(row.id), detail="User rejected proposed replan"))
    db.commit()
    return {"proposal_id": row.id, "status": "rejected"}
