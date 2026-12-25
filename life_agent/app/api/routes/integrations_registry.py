"""Provider-independent integration endpoints.

Legacy Google Calendar routes remain under /api/integrations/google for
backward compatibility; these endpoints expose the new foundation.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.services.integrations.registry import get_provider_status, list_all_status

router = APIRouter(prefix="/api/integrations/providers", tags=["integrations-v2"])


@router.get("")
def integrations_status(db: Session = Depends(get_db)):
    return list_all_status(db)


@router.get("/{kind}/{provider}/status")
def provider_status(kind: str, provider: str, db: Session = Depends(get_db)):
    try:
        return get_provider_status(db, kind, provider)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
