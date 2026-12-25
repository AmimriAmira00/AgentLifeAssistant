"""Local database backups, restore, full data export and deletion (Phase 4).

SQLite backups use the online backup API when available (consistent snapshot even
with WAL enabled), and are SHA-256 checksummed. Restores create a safety backup
first and only accept backups created by this application (verified sha256).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.config import ROOT_DIR, settings
from app.database.database import engine
from app.database.models import AuditEvent, BackupRecord
from app.services import security_service

BACKUP_DIR = ROOT_DIR / "data" / "backups"
EXPORT_DIR = ROOT_DIR / "data" / "exports"
MAX_BACKUPS = 30
RETENTION_DAYS = 30


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _db_path() -> Path:
    url = settings.database_url
    if not url.startswith("sqlite:///"):
        raise ValueError("Backup/restore is available for local SQLite databases only.")
    return Path(url[len("sqlite:///"):]).resolve()


def create_backup(db: Session, *, kind: str = "manual", note: str | None = None, actor: str = "local") -> dict[str, Any]:
    """Create a verified local backup of the SQLite database."""
    if kind not in {"manual", "pre_restore", "scheduled", "pre_update"}:
        raise ValueError("Invalid backup kind.")
    source = _db_path()
    if not source.exists():
        raise ValueError("Database file not found; nothing to back up.")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = BACKUP_DIR / f"life_agent_{stamp}.db"
    source_conn = sqlite3.connect(str(source))
    try:
        dest_conn = sqlite3.connect(str(target))
        try:
            source_conn.backup(dest_conn)
        finally:
            dest_conn.close()
    finally:
        source_conn.close()
    digest = _sha256(target)
    size = target.stat().st_size
    row = BackupRecord(
        filename=target.name, size_bytes=size, sha256=digest,
        kind=kind, note=security_service.redact(note, 240) if note else None,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    security_service.audit(db, "backup.created", actor=actor, target_type="backup", target_id=str(row.id), detail=f"{target.name} sha256={digest[:12]}")
    prune_backups(db)
    return backup_dict(row)


def backup_dict(row: BackupRecord) -> dict[str, Any]:
    return {
        "id": row.id, "filename": row.filename, "size_bytes": row.size_bytes,
        "sha256": row.sha256, "kind": row.kind, "note": row.note,
        "created_at": row.created_at.isoformat(),
    }


def list_backups(db: Session, limit: int = 30) -> list[dict[str, Any]]:
    rows = db.scalars(select(BackupRecord).order_by(BackupRecord.created_at.desc()).limit(max(1, min(limit, 100)))).all()
    result = []
    for row in rows:
        item = backup_dict(row)
        item["exists"] = (BACKUP_DIR / row.filename).is_file()
        result.append(item)
    return result


def prune_backups(db: Session) -> int:
    """Keep at most MAX_BACKUPS recent backups and drop backups older than RETENTION_DAYS."""
    rows = db.scalars(select(BackupRecord).order_by(BackupRecord.created_at.desc())).all()
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    removed = 0
    for row in rows[MAX_BACKUPS:]:
        db.delete(row)
        removed += 1
    for row in rows[:MAX_BACKUPS]:
        if row.created_at < cutoff and row.kind == "manual":
            db.delete(row)
            removed += 1
    if removed:
        db.commit()
    for path in BACKUP_DIR.glob("life_agent_*.db"):
        if not db.scalar(select(BackupRecord).where(BackupRecord.filename == path.name)):
            try:
                path.unlink()
            except OSError:
                pass
    return removed


def verify_backup(db: Session, filename: str) -> dict[str, Any]:
    """Validate a backup file's checksum and SQLite integrity before restoring."""
    if Path(filename).name != filename or ".." in filename:
        raise ValueError("Invalid backup filename.")
    row = db.scalar(select(BackupRecord).where(BackupRecord.filename == filename))
    if row is None:
        raise ValueError("Backup is not registered in this application.")
    path = BACKUP_DIR / filename
    if not path.is_file():
        raise ValueError("Backup file is missing.")
    digest = _sha256(path)
    if digest != row.sha256:
        raise ValueError("Backup checksum mismatch; file may be corrupted or modified.")
    conn = sqlite3.connect(str(path))
    try:
        integrity = conn.execute("PRAGMA quick_check").fetchone()
    finally:
        conn.close()
    ok = bool(integrity and str(integrity[0]).lower() == "ok")
    if not ok:
        raise ValueError("Backup failed SQLite integrity check.")
    return {"ok": True, **backup_dict(row)}


def restore_backup(db: Session, filename: str, *, actor: str = "local") -> dict[str, Any]:
    """Restore a verified backup, saving a pre-restore snapshot first."""
    verify_backup(db, filename)
    target = _db_path()
    safety = create_backup(db, kind="pre_restore", note=f"before restoring {filename}", actor=actor)
    db.close()
    engine.dispose()
    # Remove WAL/SHM sidecars so SQLite opens the restored file cleanly.
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(target) + suffix)
        if sidecar.exists():
            try:
                sidecar.unlink()
            except OSError:
                pass
    shutil.copyfile(BACKUP_DIR / filename, target)
    # Re-open and record the restore in the restored DB's audit trail.
    with engine.begin() as conn:
        conn.execute(
            AuditEvent.__table__.insert().values(
                actor=security_service.redact(actor, 80),
                action="backup.restored",
                target_type="backup",
                target_id=filename,
                outcome="success",
                detail=f"safety_backup={safety['filename']}",
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
    return {"ok": True, "restored": filename, "safety_backup": safety["filename"], "restart_recommended": True}


def export_data(db: Session, *, include_conversations: bool = True) -> dict[str, Any]:
    """Export all user data as plain JSON. Secrets/tokens are never included."""
    from app.database import models
    out: dict[str, Any] = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": "phase4",
        "redaction_notice": "OAuth tokens, app passwords, API keys, Fernet keys and password hashes are excluded.",
    }
    table_names = sorted(inspect(engine).get_table_names())
    for name in table_names:
        if name in {"local_auth_credentials", "local_auth_sessions", "integration_accounts"}:
            continue  # never export credentials or encrypted token blobs
        if name == "messages" and not include_conversations:
            continue
        table = models.Base.metadata.tables.get(name)
        if table is None:
            continue
        rows = db.execute(select(table)).mappings().all()
        items = []
        for row in rows:
            item = {}
            for key, value in dict(row).items():
                if isinstance(value, datetime):
                    item[key] = value.isoformat()
                elif isinstance(value, (bytes, bytearray)):
                    item[key] = "[BINARY_OMITTED]"
                elif isinstance(value, str) and any(tok in key.lower() for tok in ("token", "secret", "password", "key")):
                    item[key] = "[REDACTED]"
                else:
                    item[key] = value
            items.append(item)
        out[name] = items
    security_service.audit(db, "data.exported", detail=f"tables={len(table_names)}, conversations={include_conversations}")
    return out


def write_export_file(db: Session, *, include_conversations: bool = True) -> dict[str, Any]:
    data = export_data(db, include_conversations=include_conversations)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = EXPORT_DIR / f"life_agent_export_{stamp}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return {"ok": True, "filename": path.name, "path": str(path), "size_bytes": path.stat().st_size, "tables": len(data) - 3}


def delete_all_user_data(db: Session, *, confirmation: str, actor: str = "local") -> dict[str, Any]:
    """Irreversibly wipe all user records, documents and vector index after exact confirmation."""
    if confirmation != "DELETE ALL MY DATA":
        raise ValueError('Type "DELETE ALL MY DATA" to confirm permanent deletion.')
    safety = create_backup(db, kind="manual", note="before full data deletion", actor=actor)
    from app.database import models
    from app.services.integrations import account_service
    accounts = db.scalars(select(models.IntegrationAccount)).all()
    for account in accounts:
        try:
            account_service.disconnect_account(db, account.id)
        except Exception:
            pass
    # Delete Chroma collection and uploaded files.
    try:
        from app.services import document_service
        document_service._collection = None
        client = document_service._get_client() if hasattr(document_service, "_get_client") else None
        if client is not None:
            try:
                client.delete_collection(document_service.COLLECTION_NAME)
            except Exception:
                pass
        document_service._collection = None
    except Exception:
        pass
    for path in settings.upload_dir.glob("*"):
        if path.is_file():
            try:
                path.unlink()
            except OSError:
                pass
    table = models.Base.metadata.tables
    # Delete in dependency-safe order (children before parents).
    order = [
        "messages", "conversations", "plan_applied_edits", "sync_queue", "inbox_suggestions",
        "email_message_cache", "notification_deliveries", "habit_completions", "milestones",
        "proactive_insights", "agent_memories",
        "tasks", "calendar_events", "reminders", "documents", "habits", "projects",
        "work_preferences", "notification_preferences", "user_preferences",
        "pending_actions", "activity_logs", "integration_accounts", "local_auth_sessions",
    ]
    for name in order:
        if name in table:
            db.execute(table[name].delete())
    db.commit()
    security_service.audit(db, "data.deleted_all", actor=actor, detail=f"safety_backup={safety['filename']}")
    return {"ok": True, "safety_backup": safety["filename"], "restart_recommended": True}
