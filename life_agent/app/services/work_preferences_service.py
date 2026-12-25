"""Persistent personal working preferences used by the time-blocking planner.

Stored in the single-row `work_preferences` table. A legacy free-text
`working_hours` preference from Phase 1 is used as a fallback until structured
preferences are saved.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import ActivityLog, UserPreference, WorkPreference, utcnow

DEFAULTS = {
    "work_start": "09:00",
    "work_end": "18:00",
    "study_start": "09:00",
    "study_end": "13:00",
    "workdays": "0,1,2,3,4",
    "max_continuous_minutes": 90,
    "break_frequency_minutes": 60,
    "break_duration_minutes": 15,
    "demanding_tasks_per_day": 3,
    "preferred_activity_days": None,  # JSON dict: {"study": "0,1,2"}
    "productivity_peak": "morning",
}

ALLOWED_FIELDS = set(DEFAULTS)
PEAKS = {"morning", "afternoon", "evening"}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _zone() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _validate_time(value: str, field: str) -> str:
    if not isinstance(value, str) or not _TIME_RE.match(value.strip()):
        raise ValueError(f"{field} must be HH:MM (24-hour).")
    return value.strip()


def _validate_weekdays(value: str, field: str, *, allow_empty: bool = False) -> str:
    if value is None or not str(value).strip():
        if allow_empty:
            return ""
        raise ValueError(f"{field} must list weekdays 0-6 (Monday=0).")
    parts = [p.strip() for p in str(value).split(",") if p.strip()]
    if not parts:
        raise ValueError(f"{field} must list weekdays 0-6 (Monday=0).")
    days = []
    for p in parts:
        if not p.isdigit() or int(p) not in range(7):
            raise ValueError(f"{field} must list weekdays 0-6 (Monday=0).")
        if int(p) not in days:
            days.append(int(p))
    return ",".join(str(d) for d in sorted(days))


def _validate_int(value, field: str, lo: int, hi: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a whole number.")
    try:
        num = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a whole number.") from exc
    if num < lo or num > hi:
        raise ValueError(f"{field} must be between {lo} and {hi}.")
    return num


def _validate_activity_days(value) -> str | None:
    if value is None or value == "" or (isinstance(value, dict) and not value):
        return None
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("preferred_activity_days must be a JSON object of category -> weekdays.") from exc
    else:
        parsed = value
    if not isinstance(parsed, dict):
        raise ValueError("preferred_activity_days must be a JSON object of category -> weekdays.")
    clean = {}
    for key, days in parsed.items():
        k = str(key).strip().lower()[:80]
        if not k:
            continue
        clean[k] = _validate_weekdays(str(days), f"preferred_activity_days[{k}]")
    return json.dumps(clean, ensure_ascii=False) if clean else None


def validate_preferences(payload: dict) -> dict:
    unknown = set(payload) - ALLOWED_FIELDS
    if unknown:
        raise ValueError(f"Unknown working preference(s): {', '.join(sorted(unknown))}.")
    result = {}
    for key, value in payload.items():
        if key in {"work_start", "work_end", "study_start", "study_end"}:
            if key in {"study_start", "study_end"} and (value is None or str(value).strip() == ""):
                result[key] = ""
            else:
                result[key] = _validate_time(value, key)
        elif key in {"workdays"}:
            result[key] = _validate_weekdays(value, key)
        elif key == "productivity_peak":
            v = str(value or "").strip().lower()
            if v not in PEAKS:
                raise ValueError("productivity_peak must be morning, afternoon, or evening.")
            result[key] = v
        elif key == "max_continuous_minutes":
            result[key] = _validate_int(value, key, 30, 480)
        elif key == "break_frequency_minutes":
            result[key] = _validate_int(value, key, 15, 240)
        elif key == "break_duration_minutes":
            result[key] = _validate_int(value, key, 0, 120)
        elif key == "demanding_tasks_per_day":
            result[key] = _validate_int(value, key, 0, 10)
        elif key == "preferred_activity_days":
            result[key] = _validate_activity_days(value)
    if "work_start" in result or "work_end" in result:
        merged = {**DEFAULTS, **result}
        if merged["work_end"] <= merged["work_start"]:
            raise ValueError("work_end must be after work_start.")
    study = {**DEFAULTS, **result}
    if study["study_start"] and study["study_end"]:
        if study["study_end"] <= study["study_start"]:
            raise ValueError("study_end must be after study_start.")
    elif bool(study["study_start"]) != bool(study["study_end"]):
        raise ValueError("Set both study_start and study_end, or leave both empty.")
    return result


def _legacy_work_hours(db: Session) -> tuple[str, str] | None:
    row = db.scalar(select(UserPreference).where(UserPreference.key == "working_hours"))
    if row is None:
        return None
    match = re.search(r"(\d{1,2})(?::(\d{2}))?\s*[-–to]+\s*(\d{1,2})(?::(\d{2}))?", row.value or "", re.I)
    if not match:
        return None
    try:
        start = f"{int(match.group(1)):02d}:{match.group(2) or '00'}"
        end = f"{int(match.group(3)):02d}:{match.group(4) or '00'}"
        if _TIME_RE.match(start) and _TIME_RE.match(end) and end > start:
            return start, end
    except ValueError:
        return None
    return None


def get_work_preferences(db: Session) -> dict:
    row = db.get(WorkPreference, 1)
    if row is None:
        prefs = dict(DEFAULTS)
        legacy = _legacy_work_hours(db)
        if legacy:
            prefs["work_start"], prefs["work_end"] = legacy
        prefs["is_customized"] = False
        return prefs
    return {
        **DEFAULTS,
        "work_start": row.work_start,
        "work_end": row.work_end,
        "study_start": row.study_start or "",
        "study_end": row.study_end or "",
        "workdays": row.workdays,
        "max_continuous_minutes": int(row.max_continuous_minutes),
        "break_frequency_minutes": int(row.break_frequency_minutes),
        "break_duration_minutes": int(row.break_duration_minutes),
        "demanding_tasks_per_day": int(row.demanding_tasks_per_day),
        "preferred_activity_days": row.preferred_activity_days,
        "productivity_peak": row.productivity_peak,
        "is_customized": True,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def has_custom_preferences(db: Session) -> bool:
    return db.get(WorkPreference, 1) is not None


def update_work_preferences(db: Session, **changes) -> dict:
    clean = validate_preferences(changes)
    if not clean:
        return get_work_preferences(db)
    row = db.get(WorkPreference, 1)
    if row is None:
        row = WorkPreference(id=1, **{**DEFAULTS, **clean})
        db.add(row)
    else:
        for key, value in clean.items():
            setattr(row, key, value)
        row.updated_at = utcnow()
    db.add(ActivityLog(action="work_preferences.updated", entity_type="work_preferences", entity_id="1", detail=", ".join(sorted(clean))))
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(row)
    return get_work_preferences(db)


def apply_legacy_preference(db: Session, key: str, value: str) -> None:
    """Persist supported Phase-1 preference text into structured preferences."""
    if key == "working_hours":
        legacy = _legacy_work_hours(db)
        if legacy:
            update_work_preferences(db, work_start=legacy[0], work_end=legacy[1])


def _hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def windows_for_day(db: Session, day: date) -> dict:
    """Return local-datetime work/study/peak windows for a given day.

    Until the user saves custom preferences, working hours apply to any requested
    day (Phase 1 compatibility). Once preferences are saved, `workdays` is enforced.
    """
    prefs = dict(get_work_preferences(db))
    if not prefs["is_customized"]:
        prefs["workdays"] = "0,1,2,3,4,5,6"
    zone = _zone()
    workdays = {int(d) for d in prefs["workdays"].split(",") if d}
    is_workday = day.weekday() in workdays
    work_start = datetime.combine(day, _hhmm(prefs["work_start"]), tzinfo=zone)
    work_end = datetime.combine(day, _hhmm(prefs["work_end"]), tzinfo=zone)
    study = None
    if prefs["study_start"] and prefs["study_end"]:
        study = (
            datetime.combine(day, _hhmm(prefs["study_start"]), tzinfo=zone),
            datetime.combine(day, _hhmm(prefs["study_end"]), tzinfo=zone),
        )
    peak = prefs["productivity_peak"]
    if peak == "morning":
        p_start = work_start
        p_end = min(work_start + timedelta(hours=3), work_end)
    elif peak == "afternoon":
        p_start = max(work_start, datetime.combine(day, time(13, 0), tzinfo=zone))
        p_end = min(work_end, p_start + timedelta(hours=3))
    else:
        p_start = max(work_start, datetime.combine(day, time(16, 0), tzinfo=zone))
        p_end = work_end
    peak_window = (p_start, p_end) if p_end > p_start else None
    activity_days = {}
    if prefs["preferred_activity_days"]:
        try:
            activity_days = json.loads(prefs["preferred_activity_days"])
        except json.JSONDecodeError:
            activity_days = {}
    return {
        "preferences": prefs,
        "timezone": settings.timezone,
        "day": day.isoformat(),
        "is_workday": is_workday,
        "work_window": (work_start, work_end) if is_workday else None,
        "study_window": study if is_workday and study else None,
        "peak_window": peak_window if is_workday else None,
        "activity_days": activity_days,
    }
