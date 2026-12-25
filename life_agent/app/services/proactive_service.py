"""Deterministic, approval-gated proactive assistance (Phase 4).

Detects situations worth surfacing (clusters of deadlines, overloaded days, repeated
postponements, projects falling behind, urgent email responsibilities, calendar
conflicts, tasks with no available slot). Never mutates tasks, events, or emails:
it only creates ProactiveInsight suggestions whose status the user controls.

Proactivity levels (stored in NotificationPreference['proactive_mode']):
  - minimal:   high-severity deadlines only
  - balanced:  high + warning suggestions
  - proactive: all suggestions including informational opportunities
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import (
    CalendarEvent, EmailMessageCache, InboxSuggestion, Project, ProactiveInsight, Task,
)
from app.services import calendar_service, notification_service, security_service, time_blocking_service as tbs, work_preferences_service as wps

MODES = {"minimal", "balanced", "proactive"}
SEVERITY_ORDER = {"info": 0, "warning": 1, "high": 2}


def get_proactive_mode(db: Session) -> str:
    mode = str(notification_service.get_preferences(db).get("proactive_mode") or "minimal").lower()
    return mode if mode in MODES else "minimal"


def enabled(db: Session) -> bool:
    prefs = notification_service.get_preferences(db)
    return str(prefs.get("proactive_notifications_enabled", "false")).lower() in {"1", "true", "yes"}


def set_proactive_config(db: Session, *, mode: str | None = None, enabled_flag: bool | None = None) -> dict[str, Any]:
    if mode is not None:
        if mode not in MODES:
            raise ValueError("proactive_mode must be minimal, balanced, or proactive.")
        notification_service.set_preference(db, "proactive_mode", mode)
    if enabled_flag is not None:
        notification_service.set_preference(db, "proactive_notifications_enabled", "true" if enabled_flag else "false")
    return {
        "enabled": enabled(db),
        "mode": get_proactive_mode(db),
        "description": {
            "minimal": "Only notify about important deadlines.",
            "balanced": "Suggest improvements when necessary.",
            "proactive": "Regularly identify potential problems and recommend actions.",
        },
    }


def _min_severity(mode: str) -> int:
    return {"minimal": 2, "balanced": 1, "proactive": 0}[mode]


def _local(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=wps._zone())
    return value.astimezone(wps._zone())


def _day_str(value: date | datetime) -> str:
    return (value.date() if isinstance(value, datetime) else value).isoformat()


def _new_insight(
    db: Session,
    existing: dict[tuple[str, str], ProactiveInsight],
    *,
    kind: str,
    severity: str,
    day: str,
    title: str,
    detail: str,
    suggestions: list[str] | None = None,
    evidence: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
    ttl_days: int = 7,
) -> int:
    key = security_service.redact(dedupe_key or f"{kind}:{day}:{title[:120]}", 255)
    row = existing.get((kind, key))
    now = datetime.now(timezone.utc)
    if row is not None:
        row.title = security_service.redact(title, 240)
        row.detail = security_service.sanitize_untrusted(detail, limit=2000)
        row.suggestions_json = json.dumps(suggestions or [], ensure_ascii=False)
        row.evidence_json = json.dumps(evidence or {}, ensure_ascii=False, default=str)
        row.severity = severity
        row.expires_at = now + timedelta(days=ttl_days)
        return 0
    db.add(ProactiveInsight(
        kind=kind, severity=severity, day=day,
        title=security_service.redact(title, 240),
        detail=security_service.sanitize_untrusted(detail, limit=2000),
        suggestions_json=json.dumps(suggestions or [], ensure_ascii=False),
        evidence_json=json.dumps(evidence or {}, ensure_ascii=False, default=str),
        status="open", dedupe_key=key,
        expires_at=now + timedelta(days=ttl_days),
    ))
    return 1


def detect_opportunities(db: Session, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    """Scan live local/integration data and persist deduped insights (no side effects elsewhere)."""
    now = now or datetime.now(timezone.utc)
    mode = get_proactive_mode(db)
    min_sev = _min_severity(mode)
    start = _local(now).date()
    end = start + timedelta(days=max(1, min(days, 31)))
    rows = db.scalars(select(ProactiveInsight)).all()
    existing = {(r.kind, r.dedupe_key): r for r in rows}
    created = 0

    def add(**kwargs):
        nonlocal created
        if SEVERITY_ORDER.get(kwargs.get("severity", "info"), 0) < min_sev:
            return
        created += _new_insight(db, existing, **kwargs)

    tasks = db.scalars(select(Task).where(Task.status.not_in(["completed", "cancelled"]))).all()
    events = db.scalars(select(CalendarEvent).where(CalendarEvent.start_at >= now - timedelta(days=1), CalendarEvent.start_at <= now + timedelta(days=35))).all()
    projects = db.scalars(select(Project).where(Project.status == "active")).all()
    suggestions = db.scalars(select(InboxSuggestion).where(InboxSuggestion.status == "pending")).all()

    # 1. Several deadlines approaching simultaneously (next 3 days).
    clusters: dict[str, list[Task]] = {}
    for t in tasks:
        if t.due_at:
            due = _local(t.due_at)
            if now <= due <= now + timedelta(days=3):
                clusters.setdefault(due.date().isoformat(), []).append(t)
    for day, group in sorted(clusters.items()):
        if len(group) >= 3:
            add(
                kind="deadline_cluster", severity="high", day=day,
                title=f"{len(group)} deadlines approaching on {day}",
                detail="Tasks due on the same day: " + ", ".join(t.title for t in group[:8]) + ".",
                suggestions=[
                    "Review and approve a daily plan that prioritizes urgent/early deadlines.",
                    "Consider postponing lower-priority flexible tasks with the user's approval.",
                ],
                evidence={"task_ids": [t.id for t in group]}, dedupe_key=f"deadline_cluster:{day}",
            )

    # 2. Overloaded day (committed minutes + flexible task estimates vs working capacity).
    windows = wps.windows_for_day(db, start)  # effective preferences; safe with legacy data
    intervals = [w for w in (windows.get("work_window"), windows.get("study_window")) if w]
    capacity = 0
    if intervals:
        intervals.sort()
        cur_start, cur_end = intervals[0]
        for w_start, w_end in intervals[1:]:
            if w_start <= cur_end:
                cur_end = max(cur_end, w_end)
            else:
                capacity += max(0, int((cur_end - cur_start).total_seconds() // 60))
                cur_start, cur_end = w_start, w_end
        capacity += max(0, int((cur_end - cur_start).total_seconds() // 60))
    for offset in range(7):
        day = start + timedelta(days=offset)
        day_events = [e for e in events if _local(e.start_at).date() == day]
        fixed = sum(int((_local(e.end_at) - _local(e.start_at)).total_seconds() // 60) for e in day_events if not e.is_flexible and e.source != "local")
        due = [t for t in tasks if t.due_at and _local(t.due_at).date() <= day]
        estimated = sum(int(t.estimated_minutes or 45) for t in due)
        total = fixed + estimated
        if capacity and total > capacity * 1.15:
            add(
                kind="overloaded_day", severity="warning" if total <= capacity * 1.5 else "high",
                day=day.isoformat(),
                title=f"Planned workload exceeds available time on {day.isoformat()}",
                detail=f"About {total} min requested vs ~{capacity} min of working time ({fixed} min fixed events, {estimated} min of task estimates).",
                suggestions=[
                    "Propose a time-blocked day and explicitly show what cannot fit.",
                    "Ask the user which deadlines can move before changing anything.",
                ],
                evidence={"fixed_minutes": fixed, "estimated_minutes": estimated, "capacity_minutes": capacity},
                dedupe_key=f"overloaded_day:{day.isoformat()}:{total // 30}", ttl_days=2,
            )

    # 3. Tasks repeatedly postponed.
    for t in tasks:
        if int(t.postponed_count or 0) >= 2:
            add(
                kind="repeated_postponement", severity="warning", day=_day_str(now),
                title=f"Task postponed {t.postponed_count} times: {t.title}",
                detail="Repeated postponement may signal an unrealistic estimate, blocked dependency, or unclear scope.",
                suggestions=[
                    "Split the task into smaller steps or reduce its estimated duration.",
                    "Check whether it depends on an unfinished task.",
                ],
                evidence={"task_id": t.id, "postponed_count": t.postponed_count},
                dedupe_key=f"repeated_postponement:{t.id}",
            )

    # 4. Active projects falling behind (due date passed or within 3 days with unfinished tasks).
    for p in projects:
        if not p.due_at:
            continue
        due = _local(p.due_at)
        remaining = db.scalars(select(Task).where(Task.project_id == p.id, Task.status.not_in(["completed", "cancelled"]))).all()
        if not remaining:
            continue
        behind = due < now or (due <= now + timedelta(days=3) and len(remaining) >= 3)
        if behind:
            add(
                kind="project_behind", severity="high" if due < now else "warning", day=_day_str(due),
                title=f"Project at risk: {p.name}",
                detail=f"{len(remaining)} task(s) remain; project due {due.date().isoformat()}.",
                suggestions=[
                    "Review project summary and identify tasks blocking progress.",
                    "Re-prioritize or re-scope with the user's approval.",
                ],
                evidence={"project_id": p.id, "remaining": len(remaining)},
                dedupe_key=f"project_behind:{p.id}:{due.date().isoformat()}",
            )

    # 5. Important emails containing new responsibilities (pending suggestions only; no auto-actions).
    for s in suggestions:
        if str(s.priority or "").lower() in {"high", "urgent"}:
            add(
                kind="important_email", severity="warning", day=_day_str(now),
                title=f"Important email suggests a task: {s.title}",
                detail=f"From '{security_service.redact(s.sender, 120)}' — subject: {security_service.redact(s.subject, 180)}. Review and approve before creating a task.",
                suggestions=["Open Inbox Suggestions, review the extracted deadline, then explicitly approve or reject."],
                evidence={"suggestion_id": s.id, "message_external_id": s.message_external_id},
                dedupe_key=f"important_email:{s.id}",
            )

    # 6. Calendar conflicts (fixed vs flexible overlaps), read-only.
    window_start = datetime.combine(start, time.min, tzinfo=_local(now).tzinfo)
    window_end = datetime.combine(end + timedelta(days=7), time.min, tzinfo=_local(now).tzinfo)
    window_events = sorted(
        calendar_service.check_conflicts(db, window_start, window_end),
        key=lambda e: _local(e.start_at),
    )
    pair_count = 0
    for i, a in enumerate(window_events):
        for b in window_events[i + 1:]:
            if _local(b.start_at) >= _local(a.end_at):
                break
            pair_count += 1
            if pair_count > 20:
                break
            severity = "high" if not (a.is_flexible and b.is_flexible) else "info"
            add(
                kind="calendar_conflict", severity=severity,
                day=_day_str(now),
                title=f"Calendar conflict: {a.title} and {b.title}",
                detail=f"Events '{a.title}' and '{b.title}' overlap. Local records are unchanged.",
                suggestions=["Review the events and ask the user which one to move."],
                evidence={"event_ids": [a.id, b.id]},
                dedupe_key=f"calendar_conflict:{a.id}:{b.id}:{start.isoformat()}", ttl_days=2,
            )
        if pair_count > 20:
            break

    # 7. Task with no available time slot (deterministic blocking check, read-only).
    try:
        blocked = tbs.build_time_blocks(db, start, horizon_days=min(days, 7))
    except Exception:
        blocked = {}
    for item in (blocked.get("unscheduled") or [])[:15]:
        tid = item.get("task_id")
        if tid:
            add(
                kind="no_time_slot", severity="info", day=_day_str(now),
                title=f"No available slot found: {item.get('title', 'task')}",
                detail="The deterministic planner could not fit this task into current working hours without moving commitments.",
                suggestions=["Extend working hours for one day, split the task, or approve a partial replan."],
                evidence={"task_id": tid}, dedupe_key=f"no_time_slot:{tid}:{start.isoformat()}",
            )

    db.commit()
    mode = get_proactive_mode(db)
    visible = [insight_dict(r) for r in db.scalars(
        select(ProactiveInsight).where(ProactiveInsight.status == "open")
        .order_by(ProactiveInsight.created_at.desc())
    ).all() if SEVERITY_ORDER[r.severity] >= _min_severity(mode)]
    security_service.audit(db, "proactive.scan", detail=f"mode={mode}, new={created}, open={len(visible)}")
    return {"mode": mode, "enabled": enabled(db), "new_insights": created, "open_insights": visible}


def insight_dict(row: ProactiveInsight) -> dict[str, Any]:
    return {
        "id": row.id, "kind": row.kind, "severity": row.severity, "day": row.day,
        "title": row.title, "detail": row.detail,
        "suggestions": json.loads(row.suggestions_json or "[]"),
        "evidence": json.loads(row.evidence_json or "{}"),
        "status": row.status, "created_at": row.created_at.isoformat(),
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
    }


def list_insights(db: Session, *, status: str = "open", limit: int = 50) -> list[dict[str, Any]]:
    query = select(ProactiveInsight).order_by(ProactiveInsight.created_at.desc())
    if status != "all":
        query = query.where(ProactiveInsight.status == status)
    return [insight_dict(r) for r in db.scalars(query.limit(max(1, min(limit, 200)))).all()]


def set_insight_status(db: Session, insight_id: int, status: str, *, actor: str = "local") -> dict[str, Any]:
    if status not in {"open", "dismissed", "acted"}:
        raise ValueError("status must be open, dismissed, or acted.")
    row = db.get(ProactiveInsight, insight_id)
    if row is None:
        raise ValueError("Insight not found.")
    row.status = status
    db.commit()
    security_service.audit(db, "proactive.insight_status", actor=actor, target_type="proactive_insight", target_id=str(insight_id), detail=status)
    return insight_dict(row)


def maybe_notify(db: Session, *, force: bool = False) -> dict[str, Any]:
    """Enqueue one digest of high-severity insights if proactive notifications are enabled."""
    if not enabled(db) and not force:
        return {"skipped": True, "reason": "proactive notifications disabled"}
    insights = [r for r in db.scalars(select(ProactiveInsight).where(ProactiveInsight.status == "open")).all()
                if SEVERITY_ORDER[r.severity] >= _min_severity(get_proactive_mode(db))]
    if not insights:
        return {"skipped": True, "reason": "no open insights"}
    lines = [f"- [{r.severity.upper()}] {r.title}: {r.detail}" for r in insights[:10]]
    today = datetime.now(timezone.utc).date().isoformat()
    notification_service.enqueue(
        db, kind="proactive_digest", subject=f"Life Agent proactive highlights ({today})",
        body="Suggested items (no changes have been made automatically):\n" + "\n".join(lines),
        dedupe_key=f"proactive_digest:{today}:{get_proactive_mode(db)}:{len(insights)}",
    )
    return {"skipped": False, "count": len(insights)}
