"""Optional local application authentication (PBKDF2 + server-side session tokens).

Auth is OFF by default for single-user local installs so existing local workflows and
integrations keep working. Enable it with APP_AUTH_ENABLED=true (or in Settings) and
create a local credential with `python run.py auth-setup` or POST /api/auth/setup.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database.models import LocalAuthCredential, LocalAuthSession
from app.services import app_settings_service, security_service

SESSION_COOKIE = "life_agent_session"
SESSION_HOURS = 12
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 10
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")


def auth_enabled() -> bool:
    runtime = app_settings_service.load_settings()
    value = runtime.get("app_auth_enabled")
    if value is None or value == "":
        return str(app_settings_service.DEFAULTS.get("app_auth_enabled", "false")).lower() in {"1", "true", "yes"}
    return str(value).strip().lower() in {"1", "true", "yes"}


def set_auth_enabled(enabled: bool, db: Session | None = None) -> dict[str, Any]:
    app_settings_service.save_settings({"app_auth_enabled": "true" if enabled else "false"})
    configured = db is not None and db.scalar(select(LocalAuthCredential).limit(1)) is not None
    return {"enabled": auth_enabled(), "configured": configured}


def _hash_password(password: str, salt: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations).hex()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def setup_credential(db: Session, username: str, password: str, *, actor: str = "local") -> dict[str, Any]:
    """Create or replace the single local credential. Refuses weak passwords."""
    username = str(username or "").strip()
    password = str(password or "")
    if not _USERNAME_RE.match(username):
        raise ValueError("Username must be 3-64 characters (letters, digits, dot, dash, underscore).")
    if len(password) < 10 or len(password) > 256:
        raise ValueError("Password must be at least 10 characters.")
    salt = secrets.token_hex(16)
    iterations = 260000
    row = db.scalar(select(LocalAuthCredential).limit(1))
    if row is None:
        row = LocalAuthCredential(username=username, password_hash="", salt=salt, iterations=iterations)
        db.add(row)
    else:
        row.username = username
        row.salt = salt
        row.iterations = iterations
        row.failed_attempts = 0
        row.locked_until = None
    row.password_hash = _hash_password(password, salt, iterations)
    db.commit()
    db.refresh(row)
    # Revoke all old sessions on credential change.
    db.execute(delete(LocalAuthSession))
    db.commit()
    security_service.audit(db, "auth.credential_setup", actor=actor, target_type="local_auth", target_id=str(row.id), detail=f"username={username}")
    return {"username": row.username, "auth_enabled": auth_enabled()}


def auth_status(db: Session) -> dict[str, Any]:
    row = db.scalar(select(LocalAuthCredential).limit(1))
    sessions = db.scalars(select(LocalAuthSession).where(LocalAuthSession.revoked_at.is_(None), LocalAuthSession.expires_at > datetime.now(timezone.utc))).all()
    return {
        "enabled": auth_enabled(),
        "configured": row is not None,
        "username": row.username if row else None,
        "active_sessions": len(sessions),
    }


def authenticate(db: Session, username: str, password: str, *, ip: str | None = None) -> str:
    """Verify credentials and return a new opaque session token."""
    row = db.scalar(select(LocalAuthCredential).limit(1))
    now = datetime.now(timezone.utc)
    if row is None:
        security_service.audit(db, "auth.login_failed", outcome="failed", ip=ip, detail="no credential configured")
        raise ValueError("Local authentication is not configured. Run `python run.py auth-setup` first.")
    if row.locked_until and row.locked_until > now:
        security_service.audit(db, "auth.login_blocked", outcome="failed", ip=ip, detail="temporary lockout")
        raise ValueError("Too many failed attempts. Try again in a few minutes.")
    candidate = _hash_password(str(password or ""), row.salt, row.iterations)
    if not (hmac.compare_digest(row.username, str(username or "")) and hmac.compare_digest(candidate, row.password_hash)):
        row.failed_attempts = int(row.failed_attempts or 0) + 1
        if row.failed_attempts >= MAX_FAILED_ATTEMPTS:
            row.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            row.failed_attempts = 0
        db.commit()
        security_service.audit(db, "auth.login_failed", outcome="failed", ip=ip, detail=f"username={row.username}")
        raise ValueError("Invalid username or password.")
    row.failed_attempts = 0
    row.locked_until = None
    token = secrets.token_urlsafe(32)
    db.add(LocalAuthSession(token_hash=_token_hash(token), expires_at=now + timedelta(hours=SESSION_HOURS), last_seen_at=now))
    db.commit()
    security_service.audit(db, "auth.login", actor=row.username, ip=ip, detail="session created")
    return token


def _extract_token(request: Request) -> str | None:
    header = request.headers.get("x-life-agent-token")
    if header:
        return header.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(SESSION_COOKIE)


def validate_session(db: Session, token: str | None, *, touch: bool = True) -> str | None:
    if not token:
        return None
    now = datetime.now(timezone.utc)
    row = db.scalar(select(LocalAuthSession).where(LocalAuthSession.token_hash == _token_hash(token)))
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        return None
    if touch:
        row.last_seen_at = now
        db.commit()
    cred = db.scalar(select(LocalAuthCredential).limit(1))
    return cred.username if cred else "local"


def revoke_session(db: Session, token: str | None, *, actor: str = "local") -> None:
    if not token:
        return
    row = db.scalar(select(LocalAuthSession).where(LocalAuthSession.token_hash == _token_hash(token)))
    if row and row.revoked_at is None:
        row.revoked_at = datetime.now(timezone.utc)
        db.commit()
        security_service.audit(db, "auth.logout", actor=actor, detail="session revoked")


def require_auth(request: Request, db: Session = None) -> str:
    """FastAPI dependency protecting API routes when local auth is enabled."""
    if not auth_enabled():
        return "local"
    if db is None:
        from app.database.database import SessionLocal
        db = SessionLocal()
        try:
            return require_auth(request, db)
        finally:
            db.close()
    actor = validate_session(db, _extract_token(request))
    if actor is None:
        raise HTTPException(401, "Authentication required. Sign in with your local credentials.")
    return actor
