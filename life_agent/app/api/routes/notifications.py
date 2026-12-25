from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.services import notification_service
from app.api.schemas import NotificationPreferenceUpdate

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("/preferences")
def get_preferences(db: Session = Depends(get_db)):
    return notification_service.get_preferences(db)


@router.put("/preferences/{key}")
def set_preference(key: str, data: NotificationPreferenceUpdate, db: Session = Depends(get_db)):
    try:
        return notification_service.set_preference(db, key, data.value)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/history")
def history(limit: int = 100, db: Session = Depends(get_db)):
    return notification_service.list_history(db, limit=limit)


@router.post("/test")
def test_notification(db: Session = Depends(get_db)):
    try:
        return notification_service.send_test_notification(db)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Test notification failed: {exc}") from exc


@router.post("/run")
def run_checks(db: Session = Depends(get_db)):
    # deterministic checks + send pending
    result = notification_service.check_and_enqueue(db)
    sent = notification_service.send_pending(db)
    return {"check": result, "delivery": sent}
