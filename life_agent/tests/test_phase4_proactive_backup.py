"""Phase 4 tests: proactive assistance, connector registry, backups, export and deletion.

All records are fictional test fixtures; no live provider calls or real accounts.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database.database import Base
from app.database.models import CalendarEvent, InboxSuggestion, NotificationDelivery, Task
from app.services import backup_service, document_service, proactive_service, task_service
from app.services.integrations import connector, factory


def _isolate_settings(monkeypatch, initial=None):
    store = dict(initial or {"llm_provider": "ollama", "embedding_provider": "", "app_auth_enabled": "false"})
    from app.services import app_settings_service
    monkeypatch.setattr(app_settings_service, "load_settings", lambda: dict(store))
    def _save(updates):
        for k, v in updates.items():
            if k in app_settings_service.DEFAULTS and v not in ("", None):
                store[k] = v
        return dict(store)
    monkeypatch.setattr(app_settings_service, "save_settings", _save)
    return store


def _at(day, hour, minute=0):
    return datetime.combine(day, datetime.min.time().replace(hour=hour, minute=minute), tzinfo=timezone.utc)


def test_proactive_levels_dedupe_and_no_side_effects(db, monkeypatch):
    _isolate_settings(monkeypatch)
    now = datetime.now(timezone.utc)
    target_day = (now + timedelta(days=1)).date()

    # 3 high-priority deadlines on one day -> high-severity deadline_cluster.
    for i in range(3):
        t = task_service.create_task(
            db, f"Fictional assignment {i + 1}", priority="high",
            due_at=_at(target_day, 17), estimated_minutes=60,
        )
    # One postponed task -> warning-severity repeated_postponement.
    postponed = task_service.create_task(db, "Fictional postponed report", estimated_minutes=30)
    postponed.postponed_count = 3
    db.commit()
    # Calendar conflict between a fixed and flexible event -> high severity.
    start = _at(target_day, 9)
    db.add(CalendarEvent(title="Fictional fixed lecture", start_at=start, end_at=start + timedelta(hours=2), source="google", is_flexible=False, external_id="ext-1"))
    db.add(CalendarEvent(title="Fictional flexible study", start_at=start + timedelta(hours=1), end_at=start + timedelta(hours=3), source="local", is_flexible=True))
    # Pending high-priority inbox suggestion -> warning-severity important_email.
    db.add(InboxSuggestion(
        provider="gmail", message_external_id="msg-fictional-1",
        sender="prof.fictional@example.test", subject="Urgent: submit lab report",
        suggestion_type="task", title="Submit lab report", description="Fictional assignment email",
        priority="urgent", confidence="high", status="pending", source_ref="gmail:msg-fictional-1",
    ))
    db.commit()

    before_tasks = [(t.id, t.title, t.status, t.due_at) for t in db.scalars(select(Task)).all()]
    before_events = [(e.id, e.title, e.start_at, e.end_at) for e in db.scalars(select(CalendarEvent)).all()]
    before_suggestions = [(s.id, s.status) for s in db.scalars(select(InboxSuggestion)).all()]

    # Minimal: only high severity (deadline cluster + fixed/flexible conflict).
    proactive_service.set_proactive_config(db, mode="minimal", enabled_flag=False)
    first = proactive_service.detect_opportunities(db, days=7)
    assert first["mode"] == "minimal"
    kinds_minimal = {r["kind"] for r in first["open_insights"]}
    assert "deadline_cluster" in kinds_minimal
    assert "calendar_conflict" in kinds_minimal
    assert "repeated_postponement" not in kinds_minimal
    assert "important_email" not in kinds_minimal

    # Deduped on repeat scan.
    second = proactive_service.detect_opportunities(db, days=7)
    assert second["new_insights"] == 0

    # Balanced adds warnings.
    proactive_service.set_proactive_config(db, mode="balanced")
    balanced = proactive_service.detect_opportunities(db, days=7)
    kinds_balanced = {r["kind"] for r in balanced["open_insights"]}
    assert "repeated_postponement" in kinds_balanced
    assert "important_email" in kinds_balanced

    # Proactive adds informational items too (if scheduler finds an unschedulable task).
    proactive_service.set_proactive_config(db, mode="proactive", enabled_flag=True)
    full = proactive_service.detect_opportunities(db, days=7)
    assert full["mode"] == "proactive" and full["enabled"] is True

    # Deterministic scanning never mutates tasks, events or inbox suggestions.
    assert [(t.id, t.title, t.status, t.due_at) for t in db.scalars(select(Task)).all()] == before_tasks
    assert [(e.id, e.title, e.start_at, e.end_at) for e in db.scalars(select(CalendarEvent)).all()] == before_events
    assert [(s.id, s.status) for s in db.scalars(select(InboxSuggestion)).all()] == before_suggestions

    # User controls insight status; disabled notifications are skipped.
    assert proactive_service.maybe_notify(db)["skipped"] is False
    first_id = full["open_insights"][0]["id"]
    acted = proactive_service.set_insight_status(db, first_id, "acted")
    assert acted["status"] == "acted"
    proactive_service.set_proactive_config(db, enabled_flag=False)
    assert proactive_service.maybe_notify(db)["skipped"] is True


def test_proactive_endpoints(client, db, monkeypatch):
    _isolate_settings(monkeypatch)
    assert client.put("/api/proactive/config", json={"mode": "balanced", "enabled": True}).status_code == 200
    assert client.get("/api/proactive/config").json()["mode"] == "balanced"
    assert client.put("/api/proactive/config", json={"mode": "extreme"}).status_code == 400
    scan = client.post("/api/proactive/scan?days=3")
    assert scan.status_code == 200 and "open_insights" in scan.json()
    insights = client.get("/api/proactive/insights?status=all").json()
    assert isinstance(insights, list)
    assert client.post("/api/proactive/notify").status_code == 200
    if insights:
        assert client.patch(f"/api/proactive/insights/{insights[0]['id']}", json={"status": "dismissed"}).status_code == 200
        assert client.patch(f"/api/proactive/insights/{insights[0]['id']}", json={"status": "bogus"}).status_code == 400


def test_connector_registry_catalog_and_factory(monkeypatch):
    class _FakeEmailPlugin:
        def __init__(self, db):
            self.db = db
        def list_messages(self, query="", limit=20, unread_only=False):
            return []

    def _build(db):
        return _FakeEmailPlugin(db)

    spec = connector.register(connector.ConnectorSpec(
        kind="email", provider="fictional_mail", label="Fictional Mail", factory=_build,
        capabilities=("connect", "read"), permissions={"read": ["mail.readonly"]},
        config_hint="Fictional test connector",
    ))
    assert spec in connector.list_specs("email")
    catalog = connector.catalog()
    assert catalog["entry_point_group"] == "life_agent.connectors"
    assert any(c["provider"] == "fictional_mail" for c in catalog["external_connectors"])
    assert isinstance(factory.get_email_provider("fictional_mail", None), _FakeEmailPlugin)

    try:
        connector.register(connector.ConnectorSpec(kind="email", provider="gmail", label="Override", factory=_build))
        raise AssertionError("expected built-in override rejection")
    except ValueError as exc:
        assert "cannot be overridden" in str(exc)
    try:
        connector.register(connector.ConnectorSpec(kind="broken", provider="xyz", label="Bad", factory=_build))
        raise AssertionError("expected invalid kind rejection")
    except ValueError:
        pass
    try:
        connector.register(connector.ConnectorSpec(kind="email", provider="Bad-Name", label="Bad", factory=_build))
        raise AssertionError("expected invalid name rejection")
    except ValueError:
        pass
    assert connector.unregister("email", "fictional_mail") is True
    assert connector.get("email", "fictional_mail") is None


def test_connectors_endpoint(client, monkeypatch):
    res = client.get("/api/connectors")
    assert res.status_code == 200
    assert res.json()["developer_guide"] == "docs/CONNECTORS.md"


def test_backup_verify_restore_export_and_delete_all(monkeypatch, tmp_path):
    """Uses an isolated on-disk SQLite DB in tmp_path (never touches runtime data/)."""
    db_file = tmp_path / "fictional_life_agent.db"
    tmp_engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(tmp_engine)
    tmp_db = sessionmaker(bind=tmp_engine, expire_on_commit=False)()

    task_service.create_task(tmp_db, "Fictional backup marker", priority="high")
    tmp_db.add(NotificationDelivery(kind="test", recipient="fictional@example.test", subject="Fictional", body="Body", status="sent"))
    tmp_db.commit()
    original_task_ids = [t.id for t in tmp_db.scalars(select(Task)).all()]

    backup_dir = tmp_path / "backups"
    export_dir = tmp_path / "exports"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    (upload_dir / "fictional.txt").write_text("temporary", encoding="utf-8")
    monkeypatch.setattr(backup_service, "engine", tmp_engine)
    monkeypatch.setattr(backup_service, "_db_path", lambda: db_file)
    monkeypatch.setattr(backup_service, "BACKUP_DIR", backup_dir)
    monkeypatch.setattr(backup_service, "EXPORT_DIR", export_dir)
    monkeypatch.setattr(settings, "upload_dir", upload_dir)
    monkeypatch.setattr(document_service, "_get_client", lambda: None)

    backup = backup_service.create_backup(tmp_db, note="before fictional test mutations")
    assert backup["sha256"] and (backup_dir / backup["filename"]).is_file()
    verified = backup_service.verify_backup(tmp_db, backup["filename"])
    assert verified["ok"] is True
    assert backup_service.list_backups(tmp_db)[0]["exists"] is True
    try:
        backup_service.verify_backup(tmp_db, "..\\evil.db")
        raise AssertionError("expected invalid filename rejection")
    except ValueError:
        pass

    # Add another task, then restore earlier snapshot; a safety backup is created first.
    task_service.create_task(tmp_db, "Fictional task after backup")
    assert len(tmp_db.scalars(select(Task)).all()) == 2
    restored = backup_service.restore_backup(tmp_db, backup["filename"])
    assert restored["ok"] is True and restored["safety_backup"]
    assert [t.id for t in tmp_db.scalars(select(Task)).all()] == original_task_ids

    exported = backup_service.export_data(tmp_db)
    assert "tasks" in exported and len(exported["tasks"]) == 1
    assert "local_auth_credentials" not in exported
    assert "integration_accounts" not in exported
    assert "redaction_notice" in exported
    export_file = backup_service.write_export_file(tmp_db)
    assert (export_dir / export_file["filename"]).is_file()

    try:
        backup_service.delete_all_user_data(tmp_db, confirmation="wrong phrase")
        raise AssertionError("expected confirmation failure")
    except ValueError:
        pass
    deletion = backup_service.delete_all_user_data(tmp_db, confirmation="DELETE ALL MY DATA")
    assert deletion["ok"] is True and deletion["safety_backup"]
    assert tmp_db.scalars(select(Task)).all() == []
    assert not list(upload_dir.glob("*"))
    tmp_db.close()
    tmp_engine.dispose()
