from datetime import date
from app.services import planning_service
from app.services.task_service import create_task
from app.services.calendar_service import get_events

def test_planning_is_proposal_then_explicit_approval_saves_once(db):
    day=date(2026,9,2)
    create_task(db,"Prepare presentation",priority="high")
    proposal=planning_service.daily_plan(db,day)
    assert proposal["suggested_tasks"]
    assert get_events(db)==[]
    saved=planning_service.approve_daily_plan(db,day)
    assert len(saved)==1 and saved[0].title=="Focus: Prepare presentation"
    assert len(planning_service.approve_daily_plan(db,day))==0
