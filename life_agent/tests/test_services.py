from datetime import datetime, timedelta, timezone
import pytest
from app.services import calendar_service, task_service
from app.database.models import PendingAction, Task
from app.agent.tools.core import build_tools

def test_task_create_retrieve_and_update(db):
    due=datetime.now(timezone.utc)+timedelta(days=1)
    task=task_service.create_task(db,"Finish database assignment",priority="high",due_at=due)
    assert task.id and task.priority=="high" and task.due_at is not None
    assert task_service.get_tasks(db)[0].title=="Finish database assignment"
    updated=task_service.update_task(db,task.id,title="Submit database assignment",status="in_progress")
    assert updated.title=="Submit database assignment" and updated.status=="in_progress"

def test_sqlite_round_trip_preserves_timezone_instants(db):
    from zoneinfo import ZoneInfo
    local=datetime(2026,8,1,9,tzinfo=ZoneInfo("Africa/Casablanca"))
    task=task_service.create_task(db,"Timezone check",due_at=local)
    db.expire_all()
    fetched=db.get(Task,task.id)
    assert fetched.due_at.utcoffset()==timedelta(0)
    assert fetched.due_at.hour==8

def test_overdue_and_complete(db):
    task=task_service.create_task(db,"Past deadline",due_at=datetime.now(timezone.utc)-timedelta(days=1))
    assert [x.id for x in task_service.get_overdue_tasks(db)]==[task.id]
    task_service.complete_task(db,task.id)
    assert task_service.get_overdue_tasks(db)==[]

def test_invalid_task_inputs(db):
    with pytest.raises(ValueError): task_service.create_task(db," ")
    with pytest.raises(ValueError): task_service.create_task(db,"Bad priority",priority="critical")

def test_calendar_create_and_conflict_detection(db):
    start=datetime(2026,8,1,9,tzinfo=timezone.utc);end=start+timedelta(hours=1)
    event=calendar_service.create_event(db,"Focus",start,end)
    assert event.id
    assert calendar_service.check_conflicts(db,start+timedelta(minutes=30),end+timedelta(minutes=30))
    with pytest.raises(ValueError,match="conflict"):
        calendar_service.create_event(db,"Overlap",start+timedelta(minutes=10),end+timedelta(minutes=10))

def test_event_dates_require_timezone(db):
    with pytest.raises(ValueError,match="timezone"):
        calendar_service.create_event(db,"Invalid",datetime(2026,8,1,9),datetime(2026,8,1,10))

def test_delete_tool_only_requests_confirmation(db):
    task=task_service.create_task(db,"Do not delete yet")
    delete=next(t for t in build_tools(db) if t.name=="delete_task")
    result=delete.invoke({"task_id":task.id})
    assert 'confirmation_required' in result
    assert db.get(Task,task.id) is not None
    assert db.query(PendingAction).count()==1

def test_database_persists_session_data(db):
    task=task_service.create_task(db,"Persistent task")
    db.expire_all()
    assert db.get(Task,task.id).title=="Persistent task"
