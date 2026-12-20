from datetime import datetime, timezone
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from app.database.database import SessionLocal
from app.database.models import ActivityLog, Reminder

scheduler = BackgroundScheduler(timezone="UTC")
def notify(reminder_id: int):
    db=SessionLocal()
    try:
        reminder=db.get(Reminder,reminder_id)
        if reminder and reminder.is_active:
            db.add(ActivityLog(action="reminder.due",entity_type="reminder",entity_id=str(reminder.id),detail=reminder.title));db.commit()
            if not reminder.recurrence:
                reminder.is_active=False;db.commit()
    finally: db.close()

def _job(reminder: Reminder):
    if reminder.recurrence and reminder.recurrence.startswith("every:"):
        minutes=int(reminder.recurrence.split(":",1)[1])
        scheduler.add_job(notify,IntervalTrigger(minutes=minutes),args=[reminder.id],id=f"reminder-{reminder.id}",replace_existing=True)
    elif reminder.is_active:
        when=reminder.remind_at.replace(tzinfo=timezone.utc) if reminder.remind_at.tzinfo is None else reminder.remind_at
        if when > datetime.now(timezone.utc): scheduler.add_job(notify,DateTrigger(run_date=when),args=[reminder.id],id=f"reminder-{reminder.id}",replace_existing=True)

def start_scheduler():
    if not scheduler.running: scheduler.start()
    db=SessionLocal()
    try:
        for reminder in db.scalars(select(Reminder).where(Reminder.is_active==True)).all():
            try: _job(reminder)
            except (ValueError, TypeError): continue
    finally: db.close()

RECURRENCE_HELP = (
    "Supported recurrence is empty (one-time) or 'every:<minutes>' with a positive whole "
    "number of minutes (for example every:60 for hourly or every:1440 for daily). "
    "Calendar-style rules such as weekly are not supported."
)

def validate_recurrence(recurrence: str | None) -> str | None:
    """Validate the MVP's interval-only recurrence format."""
    if recurrence is None or not recurrence.strip():
        return None
    value = recurrence.strip()
    if value.startswith("every:"):
        minutes = value.split(":", 1)[1]
        if minutes.isdigit() and int(minutes) > 0:
            return value
    raise ValueError("Unsupported recurrence format. " + RECURRENCE_HELP)

def create_reminder(db, title: str, remind_at: datetime, recurrence: str | None = None) -> Reminder:
    if remind_at.tzinfo is None: raise ValueError("Reminder time must include a timezone.")
    recurrence = validate_recurrence(recurrence)
    row=Reminder(title=title.strip(),remind_at=remind_at,recurrence=recurrence)
    if not row.title: raise ValueError("Reminder title is required.")
    db.add(row);db.commit();db.refresh(row)
    if scheduler.running: _job(row)
    return row
