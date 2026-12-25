from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from app.database.models import CalendarEvent, EmailMessageCache, InboxSuggestion, IntegrationAccount, NotificationDelivery, Task
from app.services import inbox_intelligence_service, notification_service
from app.services.integrations.account_service import get_account, load_config, upsert_account
from app.services.integrations.registry import list_all_status


def test_provider_registry_lists_mix_and_match(db):
    status = list_all_status(db)
    kinds = {p["provider"] for p in status["email"]}
    cal = {p["provider"] for p in status["calendar"]}
    assert {"gmail", "outlook", "yahoo"}.issubset(kinds)
    assert {"local", "google", "outlook", "caldav"}.issubset(cal)
    local = [p for p in status["calendar"] if p["provider"] == "local"][0]
    assert local["connected"] is True


def test_inbox_suggestion_extract_dedupe_and_accept(db):
    msg = {
        "external_id": "m1",
        "sender": "prof@example.edu",
        "subject": "Assignment deadline",
        "snippet": "Please submit by 2026-04-20",
        "body_text": "Please submit the assignment by 2026-04-20. This is important.",
        "received_at": datetime(2026, 4, 10, tzinfo=timezone.utc),
        "is_unread": True,
        "raw": {"id": "m1"},
    }
    created = inbox_intelligence_service.ensure_suggestions_for_message(db, provider="gmail", message=msg)
    assert len(created) == 1
    again = inbox_intelligence_service.ensure_suggestions_for_message(db, provider="gmail", message=msg)
    assert len(again) == 1
    assert again[0].id == created[0].id

    accepted = inbox_intelligence_service.accept_suggestion(db, created[0].id)
    assert accepted.status == "accepted"
    assert accepted.created_task_id is not None
    task = db.get(Task, accepted.created_task_id)
    assert task is not None
    assert task.source_kind == "email"
    assert task.source_ref == "gmail:m1"

    # dedupe: accepting again does not create duplicate task
    accepted2 = inbox_intelligence_service.accept_suggestion(db, created[0].id)
    assert accepted2.created_task_id == accepted.created_task_id
    tasks = db.scalars(select(Task).where(Task.source_ref == "gmail:m1")).all()
    assert len(tasks) == 1


def test_notification_dedupe_and_history(db, monkeypatch):
    # configure recipient without SMTP send by monkeypatching send_email
    notification_service.set_preference(db, "notifications_enabled", "true")
    notification_service.set_preference(db, "notification_email_to", "test@example.com")
    notification_service.set_preference(db, "upcoming_deadline_enabled", "false")
    notification_service.set_preference(db, "overdue_enabled", "false")
    notification_service.set_preference(db, "daily_agenda_enabled", "false")
    notification_service.set_preference(db, "weekly_summary_enabled", "false")

    sent = []
    monkeypatch.setattr(notification_service, "send_email", lambda **kwargs: sent.append(kwargs) or {"ok": True})
    n1 = notification_service.enqueue(db, kind="test", subject="A", body="B", recipient="test@example.com", dedupe_key="same")
    n2 = notification_service.enqueue(db, kind="test", subject="A", body="B", recipient="test@example.com", dedupe_key="same")
    assert n1 is not None and n2 is not None
    assert n1.id == n2.id

    result = notification_service.send_pending(db)
    assert result["sent"] == 1
    rows = notification_service.list_history(db)
    assert len(rows) == 1
    assert rows[0]["status"] == "sent"
    assert rows[0]["recipient"] == "test@example.com"


def test_yahoo_config_is_not_exposed_in_status(db):
    row = upsert_account(
        db,
        kind="email",
        provider="yahoo",
        account_email="me@yahoo.com",
        status="connected",
        config={"email": "me@yahoo.com", "app_password": "super-secret", "imap_host": "imap.mail.yahoo.com"},
    )
    status = list_all_status(db)
    yahoo = [p for p in status["email"] if p["provider"] == "yahoo"][0]
    assert yahoo["config"]["app_password"] == "su***et" or yahoo["config"]["app_password"] == "***"
    # raw stored config is encrypted JSON string; ensure it is not plaintext password field in DB row
    assert row.config_json is not None
    assert "super-secret" not in row.config_json


def _stub_email():
    from app.services.integrations.base import EmailMessage
    now = datetime.now(timezone.utc)
    return type("StubEmail", (), {
        "sent": [],
        "messages": [
            EmailMessage(provider="gmail", external_id="m1", sender="prof@example.edu",
                         subject="Assignment deadline", snippet="Please submit by 2026-04-20",
                         body_text="Please submit the assignment by 2026-04-20. This is important.",
                         received_at=now, is_unread=True, raw={"id": "m1"}),
            EmailMessage(provider="gmail", external_id="m2", sender="friend@example.com",
                         subject="Lunch?", snippet="Are you free Friday?", body_text="Are you free Friday?",
                         received_at=now, is_unread=False, raw={"id": "m2"}),
        ],
        "list_messages": lambda self, query="", limit=20, unread_only=False: (
            [m for m in self.messages if not unread_only or m.is_unread][:limit]
        ),
        "send_message": lambda self, to, subject, body: self.sent.append((to, subject, body)) or {"ok": True},
    })()


def test_ai_email_opt_out_and_send_guards(db, monkeypatch):
    from fastapi.testclient import TestClient
    from app.api.main import app
    from app.api.routes import email_integrations as email_routes
    from app.database.database import get_db

    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    stub = _stub_email()
    monkeypatch.setattr(email_routes, "get_email_provider", lambda provider, session: stub)
    upsert_account(db, kind="email", provider="gmail", status="connected", token={"access_token": "fake"})

    assert notification_service.is_ai_email_processing_enabled(db) is False
    assert client.get("/api/integrations/email/gmail/messages").json()["count"] == 2
    assert db.scalars(select(InboxSuggestion)).all() == []  # no AI extraction without opt-in

    assert client.post("/api/integrations/email/gmail/send", json={"to": "a@example.com", "subject": "s", "body": "b"}).status_code == 403
    notification_service.set_preference(db, "email_send_enabled", "true")
    assert client.post("/api/integrations/email/gmail/send", json={"to": "a@example.com", "subject": "s", "body": "b"}).status_code == 400
    assert client.post("/api/integrations/email/gmail/send", json={"to": "a@example.com", "subject": "s", "body": "b", "confirm_send": True}).status_code == 200
    assert stub.sent == [("a@example.com", "s", "b")]

    notification_service.set_preference(db, "ai_email_processing_enabled", "true")
    client.get("/api/integrations/email/gmail/messages")
    assert len(db.scalars(select(InboxSuggestion)).all()) == 1
    app.dependency_overrides.clear()


def test_email_qa_grounded_in_retrieved_messages(db):
    from app.services import email_qa_service
    stub = _stub_email()
    result = email_qa_service.answer_email_question(
        db, provider="gmail", svc=stub,
        question="Do I have any important emails I haven't answered?",
    )
    assert result["retrieved_count"] == 2
    assert len(result["matches"]) == 1
    assert "Assignment deadline" in result["answer"]
    assert stub.sent == []
    empty = email_qa_service.answer_email_question(
        db, provider="gmail", svc=stub, question="Any invoices?",
    )
    assert "No matching emails" in empty["answer"]


def test_notification_retry_failure_and_deterministic_checks(db, monkeypatch):
    from datetime import timedelta
    notification_service.set_preference(db, "notifications_enabled", "true")
    notification_service.set_preference(db, "notification_email_to", "test@example.com")
    notification_service.set_preference(db, "upcoming_deadline_enabled", "true")
    notification_service.set_preference(db, "upcoming_deadline_minutes", "60")
    notification_service.set_preference(db, "overdue_enabled", "false")
    notification_service.set_preference(db, "daily_agenda_enabled", "false")
    notification_service.set_preference(db, "weekly_summary_enabled", "false")
    db.add(Task(title="Submit report", priority="high", due_at=datetime.now(timezone.utc) + timedelta(minutes=20)))
    db.commit()

    now = datetime.now(timezone.utc)
    c1 = notification_service.check_and_enqueue(db, now=now)
    c2 = notification_service.check_and_enqueue(db, now=now)
    assert c1["enqueued"] >= 1 and c2["enqueued"] == 0

    monkeypatch.setattr(notification_service, "send_email", lambda **kw: (_ for _ in ()).throw(RuntimeError("SMTP down")))
    for _ in range(3):
        notification_service.send_pending(db)
    failed = [r for r in notification_service.list_history(db) if r["status"] == "failed"]
    assert failed and failed[0]["attempts"] == 3 and "SMTP down" in failed[0]["last_error"]

    monkeypatch.setattr(notification_service, "send_email", lambda **kw: {"ok": True})
    assert notification_service.send_test_notification(db)["ok"] is True


def test_calendar_sync_dedupe_conflicts_and_read_only(db, monkeypatch):
    from datetime import timedelta
    from app.services import calendar_integration_service, calendar_service
    from app.services.integrations.base import CalendarRemoteEvent

    start = datetime.now(timezone.utc) + timedelta(days=3)
    end = start + timedelta(hours=1)
    class StubCalendar:
        def __init__(self):
            self.events = {"ext1": CalendarRemoteEvent(provider="caldav", external_id="ext1", title="Study group", start_at=start, end_at=end)}
        def list_events(self, s, e): return list(self.events.values())
        def create_event(self, ev):
            self.events["ext2"] = CalendarRemoteEvent(provider="caldav", external_id="ext2", title=ev["title"], start_at=ev["start_at"], end_at=ev["end_at"])
            return self.events["ext2"]
        def update_event(self, eid, ev):
            self.events[eid] = CalendarRemoteEvent(provider="caldav", external_id=eid, title=ev["title"], start_at=ev["start_at"], end_at=ev["end_at"])
            return self.events[eid]
        def delete_event(self, eid): self.events.pop(eid, None)

    upsert_account(db, kind="calendar", provider="caldav", status="connected", config={"url": "https://caldav.example.test", "username": "u", "password": "p"})
    monkeypatch.setattr(calendar_integration_service, "get_calendar_provider", lambda provider, session: StubCalendar())
    assert calendar_integration_service.sync_provider_calendar(db, "caldav")["pulled"] == 1
    assert calendar_integration_service.sync_provider_calendar(db, "caldav")["pulled"] == 1
    mirrored = db.scalars(select(CalendarEvent).where(CalendarEvent.source_provider == "caldav")).all()
    assert len(mirrored) == 1
    try:
        calendar_service.update_event(db, mirrored[0].id, title="Edit externally managed")
        raise AssertionError("external mirrored events must be read-only locally")
    except ValueError:
        pass
    try:
        calendar_integration_service.create_external_event(db, "caldav", title="Clash", start_at=start, end_at=end)
        raise AssertionError("conflicting event should be rejected")
    except ValueError:
        pass
    free = start + timedelta(days=1)
    created = calendar_integration_service.create_external_event(db, "caldav", title="New event", start_at=free, end_at=free + timedelta(hours=1))
    assert calendar_integration_service.update_external_event(db, "caldav", created["external_id"], title="Updated", start_at=free, end_at=free + timedelta(hours=1))["ok"]
    assert calendar_integration_service.delete_external_event(db, "caldav", created["external_id"])["ok"]


def test_auth_failure_status_and_disconnect_revoke(db, monkeypatch):
    from app.services.integrations import account_service
    assert account_service.normalize_error_status(Exception("invalid_grant")) == "authentication_expired"
    assert account_service.normalize_error_status(Exception("401 Unauthorized")) == "authentication_expired"
    assert account_service.normalize_error_status(Exception("network timeout")) == "sync_failed"
    upsert_account(db, kind="email", provider="outlook", status="connected", token={"access_token": "tok", "refresh_token": "ref"}, scopes=["Mail.Read"])
    monkeypatch.setattr(account_service, "revoke_remote", lambda kind, provider, row: "google_token_revoked")
    account_service.disconnect_account(db, "email", "outlook")
    row = account_service.get_account(db, "email", "outlook")
    assert row.status == "disconnected"
    assert account_service.load_token(row) == {}
    assert row.scopes is None


def test_notifications_work_without_llm(db, monkeypatch):
    from app.services import llm_service
    def boom(*a, **kw): raise RuntimeError("LLM unavailable")
    monkeypatch.setattr(llm_service, "build_chat_model", boom)
    notification_service.set_preference(db, "notifications_enabled", "true")
    notification_service.set_preference(db, "notification_email_to", "test@example.com")
    monkeypatch.setattr(notification_service, "send_email", lambda **kw: {"ok": True})
    assert notification_service.check_and_enqueue(db)["enabled"] is True
    assert notification_service.send_test_notification(db)["ok"] is True
