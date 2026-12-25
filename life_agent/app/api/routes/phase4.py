"""Phase 4 endpoints: auth, advanced memory, proactive assistance, privacy, backups."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.schemas import (
    AuthLogin, AuthSetup, AuthToggle, BackupNote, DataDeletionRequest, ExportRequest,
    InsightStatus, MemoryCreate, MemoryUpdate, ProactiveConfig, RestoreRequest,
)
from app.database.database import get_db
from app.services import auth_service, backup_service, memory_service, proactive_service, security_service
from app.services.integrations import connector

router = APIRouter(tags=["phase4"])


def _actor(request: Request) -> str:
    return getattr(request.state, "actor", "local")


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _bad(exc: Exception):
    return HTTPException(400, str(exc))


# ---------------- Local authentication ----------------

@router.get("/api/auth/status")
def auth_status(db: Session = Depends(get_db)):
    return auth_service.auth_status(db)


@router.post("/api/auth/setup")
def auth_setup(data: AuthSetup, request: Request, db: Session = Depends(get_db)):
    try:
        result = auth_service.setup_credential(db, data.username, data.password, actor=_actor(request))
        if data.enable_auth:
            auth_service.set_auth_enabled(True, db)
        return {**result, "auth_enabled": auth_service.auth_enabled()}
    except ValueError as exc:
        raise _bad(exc) from exc


@router.post("/api/auth/enable")
def auth_enable(data: AuthToggle, request: Request, db: Session = Depends(get_db)):
    status = auth_service.auth_status(db)
    if data.enabled and not status["configured"]:
        raise HTTPException(400, "Create local credentials with POST /api/auth/setup before enabling authentication.")
    result = auth_service.set_auth_enabled(data.enabled, db)
    security_service.audit(db, "auth.mode_changed", actor=_actor(request), detail=f"enabled={data.enabled}")
    return {**result, "configured": status["configured"]}


@router.post("/api/auth/login")
def auth_login(data: AuthLogin, request: Request, db: Session = Depends(get_db)):
    try:
        token = auth_service.authenticate(db, data.username, data.password, ip=_client_ip(request))
    except ValueError as exc:
        raise HTTPException(401, str(exc)) from exc
    response = JSONResponse({"ok": True, "username": data.username, "token": token})
    response.set_cookie(
        auth_service.SESSION_COOKIE, token, httponly=True, samesite="lax",
        secure=request.url.scheme == "https", max_age=auth_service.SESSION_HOURS * 3600,
    )
    return response


@router.post("/api/auth/logout")
def auth_logout(request: Request, db: Session = Depends(get_db)):
    auth_service.revoke_session(db, auth_service._extract_token(request), actor=_actor(request))
    response = JSONResponse({"ok": True})
    response.delete_cookie(auth_service.SESSION_COOKIE)
    return response


# ---------------- Advanced agent memory ----------------

@router.get("/api/memory/overview")
def memory_overview(db: Session = Depends(get_db)):
    return memory_service.memory_overview(db)


@router.get("/api/memory")
def list_memories(category: str | None = None, include_inactive: bool = False, include_stale: bool = True, limit: int = 100, db: Session = Depends(get_db)):
    try:
        return memory_service.list_memories(db, category=category, include_inactive=include_inactive, include_stale=include_stale, limit=limit)
    except ValueError as exc:
        raise _bad(exc) from exc


@router.post("/api/memory", status_code=201)
def save_memory(data: MemoryCreate, request: Request, db: Session = Depends(get_db)):
    try:
        return memory_service.remember(
            db, data.content, category=data.category, key=data.key, source=data.source,
            confidence=data.confidence, valid_until=data.valid_until, replace=data.replace,
        )
    except ValueError as exc:
        raise _bad(exc) from exc


@router.patch("/api/memory/{memory_id}")
def correct_memory(memory_id: int, data: MemoryUpdate, request: Request, db: Session = Depends(get_db)):
    try:
        return memory_service.correct_memory(db, memory_id, data.content, confidence=data.confidence)
    except ValueError as exc:
        raise _bad(exc) from exc


@router.delete("/api/memory/{memory_id}")
def delete_memory(memory_id: int, request: Request, db: Session = Depends(get_db)):
    try:
        return memory_service.delete_memory(db, memory_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/api/memory")
def clear_memories(request: Request, category: str | None = None, db: Session = Depends(get_db)):
    try:
        return memory_service.clear_memories(db, category=category)
    except ValueError as exc:
        raise _bad(exc) from exc


# ---------------- Proactive assistance ----------------

@router.get("/api/proactive/config")
def proactive_config(db: Session = Depends(get_db)):
    return {"enabled": proactive_service.enabled(db), "mode": proactive_service.get_proactive_mode(db),
            "levels": {"minimal": "Only important deadlines", "balanced": "Suggest improvements when necessary", "proactive": "Regularly identify potential problems"}}


@router.put("/api/proactive/config")
def update_proactive_config(data: ProactiveConfig, request: Request, db: Session = Depends(get_db)):
    try:
        result = proactive_service.set_proactive_config(db, mode=data.mode, enabled_flag=data.enabled)
    except ValueError as exc:
        raise _bad(exc) from exc
    security_service.audit(db, "proactive.config_updated", actor=_actor(request), detail=f"{result}")
    return result


@router.post("/api/proactive/scan")
def proactive_scan(request: Request, days: int = 7, db: Session = Depends(get_db)):
    return proactive_service.detect_opportunities(db, days=max(1, min(days, 31)))


@router.get("/api/proactive/insights")
def proactive_insights(status: str = "open", limit: int = 50, db: Session = Depends(get_db)):
    return proactive_service.list_insights(db, status=status, limit=limit)


@router.patch("/api/proactive/insights/{insight_id}")
def update_insight(insight_id: int, data: InsightStatus, request: Request, db: Session = Depends(get_db)):
    try:
        return proactive_service.set_insight_status(db, insight_id, data.status, actor=_actor(request))
    except ValueError as exc:
        raise _bad(exc) from exc


@router.post("/api/proactive/notify")
def proactive_notify(request: Request, db: Session = Depends(get_db)):
    result = proactive_service.maybe_notify(db)
    notification_service_send = None
    if not result.get("skipped"):
        from app.services import notification_service
        notification_service_send = notification_service.send_pending(db)
    return {**result, "delivery": notification_service_send}


# ---------------- Privacy, connectors, backups, export/delete ----------------

@router.get("/api/privacy")
def privacy(request: Request):
    return security_service.privacy_disclosure()


@router.get("/api/audit")
def audit_events(limit: int = 100, db: Session = Depends(get_db)):
    from sqlalchemy import select
    from app.database.models import AuditEvent
    rows = db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(max(1, min(limit, 300)))).all()
    return [
        {"id": r.id, "actor": r.actor, "action": r.action, "target_type": r.target_type,
         "target_id": r.target_id, "outcome": r.outcome, "detail": r.detail,
         "created_at": r.created_at.isoformat()}
        for r in rows
    ]


@router.get("/api/connectors")
def connectors_catalog():
    return connector.catalog()


@router.get("/api/backups")
def list_backups(limit: int = 30, db: Session = Depends(get_db)):
    return backup_service.list_backups(db, limit=limit)


@router.post("/api/backups", status_code=201)
def create_backup(request: Request, data: BackupNote | None = None, db: Session = Depends(get_db)):
    try:
        return backup_service.create_backup(db, note=data.note if data else None, actor=_actor(request))
    except ValueError as exc:
        raise _bad(exc) from exc


@router.get("/api/backups/{filename}/verify")
def verify_backup(filename: str, db: Session = Depends(get_db)):
    try:
        return backup_service.verify_backup(db, filename)
    except ValueError as exc:
        raise _bad(exc) from exc


@router.post("/api/backups/restore")
def restore_backup(data: RestoreRequest, request: Request, db: Session = Depends(get_db)):
    try:
        return backup_service.restore_backup(db, data.filename, actor=_actor(request))
    except ValueError as exc:
        raise _bad(exc) from exc


@router.get("/api/data/export")
def export_data(include_conversations: bool = True, db: Session = Depends(get_db)):
    return backup_service.export_data(db, include_conversations=include_conversations)


@router.post("/api/data/export-file")
def export_file(data: ExportRequest | None = None, db: Session = Depends(get_db)):
    return backup_service.write_export_file(db, include_conversations=data.include_conversations if data else True)


@router.post("/api/data/delete-all")
def delete_all_data(data: DataDeletionRequest, request: Request, db: Session = Depends(get_db)):
    try:
        return backup_service.delete_all_user_data(db, confirmation=data.confirmation, actor=_actor(request))
    except ValueError as exc:
        raise _bad(exc) from exc
