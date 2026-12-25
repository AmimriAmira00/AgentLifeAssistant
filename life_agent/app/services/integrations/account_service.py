from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import ActivityLog, IntegrationAccount, utcnow
from app.services.integrations.crypto import decrypt_text, encrypt_text


SUPPORTED_EMAIL = {"gmail", "outlook", "yahoo"}
SUPPORTED_CALENDAR = {"google", "outlook", "caldav"}


def _mask_secret(value: str | None) -> str | None:
    if not value:
        return value
    if len(value) <= 6:
        return "***"
    return value[:2] + "***" + value[-2:]


def get_account(db: Session, kind: str, provider: str) -> IntegrationAccount | None:
    return db.scalar(
        select(IntegrationAccount).where(IntegrationAccount.kind == kind, IntegrationAccount.provider == provider)
    )


def _dump_encrypted(value: dict[str, Any] | None) -> str | None:
    if value is None:
        return None
    return encrypt_text(json.dumps(value, ensure_ascii=False))


def _load_encrypted(value: str | None) -> dict[str, Any]:
    raw = decrypt_text(value)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def upsert_account(
    db: Session,
    *,
    kind: str,
    provider: str,
    account_email: str | None = None,
    status: str = "disconnected",
    scopes: list[str] | None = None,
    config: dict[str, Any] | None = None,
    token: dict[str, Any] | None = None,
    last_error: str | None = None,
    last_sync_at=None,
) -> IntegrationAccount:
    row = get_account(db, kind, provider)
    if row is None:
        row = IntegrationAccount(kind=kind, provider=provider)
        db.add(row)
    if account_email is not None or not row.account_email:
        row.account_email = account_email or row.account_email
    row.status = status
    if scopes is not None:
        row.scopes = json.dumps(scopes)
    if config is not None:
        row.config_json = _dump_encrypted(config)
    if token is not None:
        row.token_json = _dump_encrypted(token)
    row.last_error = last_error
    if last_sync_at is not None:
        row.last_sync_at = last_sync_at
    row.updated_at = utcnow()
    db.add(ActivityLog(action=f"integration.{kind}.{provider}.status", entity_type="integration", entity_id=f"{kind}:{provider}", detail=status))
    db.commit()
    db.refresh(row)
    return row


def set_status(db: Session, kind: str, provider: str, status: str, *, last_error: str | None = None, last_sync_at=None) -> IntegrationAccount:
    row = get_account(db, kind, provider)
    if row is None:
        row = IntegrationAccount(kind=kind, provider=provider)
        db.add(row)
    row.status = status
    row.last_error = last_error
    if last_sync_at is not None:
        row.last_sync_at = last_sync_at
    row.updated_at = utcnow()
    db.commit(); db.refresh(row)
    return row


def normalize_error_status(exc: Exception) -> str:
    """Map provider auth failures to clear, consistent integration states."""
    msg = str(exc).lower()
    if any(k in msg for k in ("invalid_grant", "expired", "revoked", "unauthorized", "401", "token has been expired", "authentication failed", "invalid credentials")):
        return "authentication_expired"
    return "sync_failed"


def revoke_remote(kind: str, provider: str, row: IntegrationAccount | None) -> str | None:
    """Best-effort provider-side token revocation. Returns a short note or None."""
    if row is None or provider not in {"gmail", "outlook"}:
        return None
    token = load_token(row)
    if not token or not token.get("access_token"):
        return None
    access = token["access_token"]
    try:
        import httpx
        if provider == "gmail":
            res = httpx.post("https://oauth2.googleapis.com/revoke", params={"token": access}, timeout=8)
            return "google_token_revoked" if res.status_code == 200 else "google_revoke_not_confirmed"
        if provider == "outlook":
            from app.config import settings
            res = httpx.post(
                f"https://login.microsoftonline.com/{settings.microsoft_tenant}/oauth2/v2.0/logout",
                params={"access_token": access},
                timeout=8,
            )
            return "microsoft_logout_requested" if res.status_code in (200, 302, 400) else "microsoft_revoke_not_confirmed"
    except Exception:
        return "remote_revoke_unavailable"
    return None


def disconnect_account(db: Session, kind: str, provider: str) -> IntegrationAccount:
    row = get_account(db, kind, provider)
    revoke_note = revoke_remote(kind, provider, row)
    if row is None:
        row = IntegrationAccount(kind=kind, provider=provider, status="disconnected")
        db.add(row)
    row.status = "disconnected"
    row.token_json = None
    row.config_json = None
    row.scopes = None
    row.account_email = None
    row.last_error = None
    row.last_sync_at = None
    row.updated_at = utcnow()
    db.add(ActivityLog(action=f"integration.{kind}.{provider}.disconnected", entity_type="integration", entity_id=f"{kind}:{provider}", detail=revoke_note or "local_credentials_removed"))
    db.commit(); db.refresh(row)
    return row


def account_status(row: IntegrationAccount | None, *, kind: str, provider: str) -> dict[str, Any]:
    config = load_config(row)
    safe_config = {}
    for k, v in config.items():
        if any(s in k.lower() for s in ("password", "secret", "token", "key", "credential")):
            safe_config[k] = _mask_secret(str(v)) if v is not None else None
        else:
            safe_config[k] = v
    return {
        "kind": kind,
        "provider": provider,
        "connected": bool(row and row.status in {"connected", "synchronizing", "synchronized"}),
        "status": (row.status if row else "disconnected"),
        "account_email": row.account_email if row else None,
        "scopes": json.loads(row.scopes) if row and row.scopes else [],
        "config": safe_config,
        "last_sync_at": row.last_sync_at.isoformat() if row and row.last_sync_at else None,
        "last_error": row.last_error if row else None,
    }


def load_config(row: IntegrationAccount | None) -> dict[str, Any]:
    if not row or not row.config_json:
        return {}
    return _load_encrypted(row.config_json)


def load_token(row: IntegrationAccount | None) -> dict[str, Any]:
    if not row or not row.token_json:
        return {}
    return _load_encrypted(row.token_json)


def store_token(db: Session, *, kind: str, provider: str, token: dict[str, Any], account_email: str | None = None, scopes: list[str] | None = None, status: str = "connected") -> IntegrationAccount:
    return upsert_account(db, kind=kind, provider=provider, account_email=account_email, status=status, scopes=scopes, token=token, last_error=None)


def save_token(db: Session, *, kind: str, provider: str, token: dict[str, Any]) -> IntegrationAccount | None:
    """Persist a refreshed OAuth token without changing account status/scopes."""
    row = get_account(db, kind, provider)
    if row is None:
        return None
    row.token_json = _dump_encrypted(token)
    row.updated_at = utcnow()
    db.commit()
    return row
