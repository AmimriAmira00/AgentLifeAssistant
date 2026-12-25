"""Regression tests for local document Q&A, approval-gated planner edits, and Google sync."""

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import select

from app.api import main as api_main
from app.api.main import app
from app.agent.tools.core import build_tools
from app.config import settings
from app.database import models  # noqa: F401 - registers models for the test engine
from app.database.database import get_db
from app.database.models import CalendarEvent, Document, Message, Reminder, SyncQueue
from app.services import (
    calendar_service,
    document_service,
    google_sync_service,
    planning_service,
    reminder_service,
    task_service,
)


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(api_main, "init_db", lambda: None)
    monkeypatch.setattr(api_main.reminder_service, "start_scheduler", lambda: None)
    monkeypatch.setattr(api_main.google_sync_service, "start_polling", lambda scheduler: None)
    app.dependency_overrides[get_db] = lambda: db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

class FakeEmbeddings:
    def embed_documents(self, texts):
        return [[float(index + 1), 0.5] for index, _ in enumerate(texts)]

    def embed_query(self, text):
        return [1.0, 0.5]


class FakeCollection:
    def __init__(self):
        self.rows = {}

    def count(self):
        return len(self.rows)

    def upsert(self, ids, documents, embeddings, metadatas):
        for item_id, text, metadata in zip(ids, documents, metadatas):
            self.rows[item_id] = {"text": text, "metadata": metadata}

    def query(self, query_embeddings, n_results, include):
        items = list(self.rows.values())[:n_results]
        return {
            "documents": [[item["text"] for item in items]],
            "metadatas": [[item["metadata"] for item in items]],
            "distances": [[0.1 for _ in items]],
        }

    def get(self, where=None):
        document_id = (where or {}).get("document_id")
        return {
            "ids": [
                item_id for item_id, row in self.rows.items()
                if row["metadata"].get("document_id") == document_id
            ]
        }

    def delete(self, ids):
        for item_id in ids:
            self.rows.pop(item_id, None)


@pytest.fixture
def fake_vector_store(monkeypatch):
    collection = FakeCollection()
    monkeypatch.setattr(document_service, "_get_collection", lambda: collection)
    monkeypatch.setattr(document_service, "_get_embeddings", lambda: FakeEmbeddings())
    return collection


def _plan_setup(db):
    zone = ZoneInfo(settings.timezone)
    day = date(2026, 10, 5)
    movable = calendar_service.create_event(
        db, "Flexible check-in",
        datetime.combine(day, time(9), tzinfo=zone),
        datetime.combine(day, time(10), tzinfo=zone),
        is_flexible=True,
    )
    fixed = calendar_service.create_event(
        db, "Fixed workshop",
        datetime.combine(day, time(10), tzinfo=zone),
        datetime.combine(day, time(17), tzinfo=zone),
        source="google", is_flexible=False,
    )
    task_service.create_task(db, "Write report", priority="urgent")
    return day, movable, fixed


# ---------------------------------------------------------------------------
# Document extraction, indexing, retrieval, and API
# ---------------------------------------------------------------------------

def test_extract_text_supports_txt_and_docx(tmp_path):
    txt = tmp_path / "notes.txt"
    txt.write_text("Local meeting notes", encoding="utf-8")
    assert document_service.extract_text(txt) == "Local meeting notes"

    from docx import Document as DocxDocument
    doc = DocxDocument()
    doc.add_paragraph("Paragraph one")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "A"
    table.cell(0, 1).text = "B"
    docx_path = tmp_path / "notes.docx"
    doc.save(str(docx_path))
    text = document_service.extract_text(docx_path)
    assert "Paragraph one" in text
    assert "A | B" in text

    bad = tmp_path / "notes.md"
    bad.write_text("ignored", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported file type"):
        document_service.extract_text(bad)


def test_index_and_search_use_local_embeddings(db, tmp_path, fake_vector_store):
    path = tmp_path / "guide.txt"
    path.write_text("Project renewal terms. " * 200, encoding="utf-8")
    row = document_service.index_document(db, "guide.txt", path)
    assert row.chunk_count >= 2
    assert len(fake_vector_store.rows) == row.chunk_count
    assert all(
        meta["filename"] == "guide.txt"
        for meta in (entry["metadata"] for entry in fake_vector_store.rows.values())
    )

    hits = document_service.search("renewal")
    assert hits
    assert hits[0]["filename"] == "guide.txt"
    assert "chunk_index" in hits[0]


def test_answer_uses_only_retrieved_excerpts_and_cites_sources(db, tmp_path, fake_vector_store):
    path = tmp_path / "policy.txt"
    path.write_text("Annual leave accrues monthly.", encoding="utf-8")
    document_service.index_document(db, "policy.txt", path)
    captured = {}

    def invoke(messages):
        captured["messages"] = messages
        return SimpleNamespace(content="Accrues monthly [policy.txt · chunk 0].")

    answer = document_service.answer("How does leave accrue?", llm=SimpleNamespace(invoke=invoke))
    assert "policy.txt · chunk 0" in answer
    assert "document excerpts" in captured["messages"][0].content.lower()
    assert "Annual leave accrues monthly." in captured["messages"][1].content


def test_answer_without_indexed_documents_is_explicit(db, fake_vector_store):
    answer = document_service.answer("Anything?")
    assert "don't have any indexed documents" in answer.lower()


def test_document_search_tool_is_exposed_to_agent(db):
    assert "search_documents" in [tool.name for tool in build_tools(db)]


def test_document_upload_list_ask_and_confirmed_delete(
    client, db, tmp_path, monkeypatch, fake_vector_store
):
    monkeypatch.setattr(settings, "upload_dir", tmp_path)
    bad = client.post(
        "/api/documents",
        files={"file": ("bad.md", b"not supported", "text/markdown")},
    )
    assert bad.status_code == 400
    assert "PDF, DOCX, or TXT" in bad.json()["detail"]

    uploaded = client.post(
        "/api/documents",
        files={"file": ("notes.txt", b"Renewal terms. " * 200, "text/plain")},
    )
    assert uploaded.status_code == 201
    doc = uploaded.json()
    assert doc["filename"] == "notes.txt"
    assert doc["chunk_count"] >= 2
    assert len(list(tmp_path.iterdir())) == 1  # stored under the patched temp upload folder

    listed = client.get("/api/documents")
    assert listed.status_code == 200
    assert [item["filename"] for item in listed.json()] == ["notes.txt"]

    monkeypatch.setattr(
        document_service, "answer",
        lambda question, llm=None, top_k=None: "Renewal is annual [notes.txt · chunk 0].",
    )
    asked = client.post("/api/documents/ask", json={"question": "What is the term?"})
    assert asked.status_code == 200
    assert "chunk 0" in asked.json()["answer"]

    deletion = client.delete(f"/api/documents/{doc['id']}")
    assert deletion.status_code == 200
    pending_id = deletion.json()["pending_action_id"]
    assert db.query(Document).count() == 1  # not deleted until confirmed
    confirmed = client.post(
        f"/api/pending-actions/{pending_id}/confirm", json={"approved": True}
    )
    assert confirmed.status_code == 200
    assert db.query(Document).count() == 0
    assert client.get("/api/documents").json() == []


# ---------------------------------------------------------------------------
# Planner proposals and approval-gated edits
# ---------------------------------------------------------------------------

def test_daily_plan_proposes_edits_without_writing_anything(db):
    day, movable, fixed = _plan_setup(db)
    proposal = planning_service.daily_plan(db, day)
    assert proposal["events"]
    assert proposal["proposed_edits"]
    assert proposal["proposed_edits"][0]["event_id"] == movable.id
    assert "Made room" in proposal["proposed_edits"][0]["reason"]
    assert db.query(CalendarEvent).count() == 2
    db.expire_all()
    assert db.get(CalendarEvent, movable.id).start_at == movable.start_at


def test_approved_edits_apply_with_focus_blocks_and_reapproval_is_noop(db):
    day, movable, fixed = _plan_setup(db)
    original_start = movable.start_at
    proposal = planning_service.daily_plan(db, day)
    edit_id = proposal["proposed_edits"][0]["event_id"]

    result = planning_service.apply_plan_changes(db, day, [edit_id], include_focus_blocks=True)
    assert len(result["edits_applied"]) == 1
    assert len(result["created"]) == 1
    assert result["created"][0].title == "Focus: Write report"

    db.expire_all()
    moved = db.get(CalendarEvent, movable.id)
    assert moved.start_at != original_start
    assert moved.start_at.isoformat() == datetime.fromisoformat(
        proposal["proposed_edits"][0]["new_start"]
    ).astimezone(timezone.utc).isoformat()
    unchanged = db.get(CalendarEvent, fixed.id)
    assert unchanged.title == "Fixed workshop"
    assert unchanged.start_at == fixed.start_at

    second = planning_service.apply_plan_changes(db, day, [edit_id], include_focus_blocks=True)
    assert second["edits_applied"] == []
    assert second["created"] == []
    assert db.query(CalendarEvent).count() == 3


def test_unaccepted_event_move_is_not_applied(db):
    day, movable, _fixed = _plan_setup(db)
    original_start = movable.start_at
    planning_service.apply_plan_changes(db, day, [], include_focus_blocks=False)
    db.expire_all()
    assert db.get(CalendarEvent, movable.id).start_at == original_start


def test_conflict_rolls_back_edits_and_focus_blocks(db, monkeypatch):
    day, movable, _fixed = _plan_setup(db)
    original_start = movable.start_at
    proposal = planning_service.daily_plan(db, day)
    edit_id = proposal["proposed_edits"][0]["event_id"]

    def raise_conflict(*_args, **_kwargs):
        raise ValueError("synthetic calendar conflict")

    monkeypatch.setattr(planning_service, "check_conflicts", raise_conflict)
    with pytest.raises(ValueError, match="synthetic calendar conflict"):
        planning_service.apply_plan_changes(db, day, [edit_id], include_focus_blocks=True)

    db.expire_all()
    assert db.get(CalendarEvent, movable.id).start_at == original_start
    assert db.query(CalendarEvent).count() == 2


def test_unknown_edit_id_is_rejected(db):
    day, _movable, _fixed = _plan_setup(db)
    with pytest.raises(ValueError, match="Unknown or expired proposed edit ids"):
        planning_service.apply_plan_changes(db, day, [999999], include_focus_blocks=True)


def test_api_apply_plan_endpoint_returns_counts(client, db):
    day, _movable, _fixed = _plan_setup(db)
    proposal = planning_service.daily_plan(db, day)
    response = client.post(
        "/api/plan/apply",
        json={
            "day": day.isoformat(),
            "accepted_edit_ids": [proposal["proposed_edits"][0]["event_id"]],
        },
    )
    assert response.status_code == 200
    assert response.json()["saved_count"] == 1
    assert len(response.json()["edits_applied"]) == 1


# ---------------------------------------------------------------------------
# Google Calendar sync
# ---------------------------------------------------------------------------

def test_local_event_changes_queue_only_when_sync_enabled(db, monkeypatch):
    monkeypatch.setattr(settings, "google_sync_enabled", False)
    start = datetime(2026, 10, 6, 9, tzinfo=timezone.utc)
    calendar_service.create_event(db, "No queue", start, start + timedelta(hours=1))
    assert db.query(SyncQueue).count() == 0

    monkeypatch.setattr(settings, "google_sync_enabled", True)
    event = calendar_service.create_event(
        db, "Push me", start + timedelta(hours=2), start + timedelta(hours=3)
    )
    row = db.scalar(select(SyncQueue).where(SyncQueue.event_id == event.id))
    assert row is not None and row.action == "create" and row.status == "pending"


def test_google_pull_mirrors_remote_events_as_read_only(db, monkeypatch):
    service = MagicMock()
    service.events.return_value.list.return_value.execute.return_value = {
        "items": [{
            "id": "google-1",
            "summary": "Remote meeting",
            "description": "From Google",
            "location": "Online",
            "start": {"dateTime": "2026-10-07T09:00:00+00:00"},
            "end": {"dateTime": "2026-10-07T10:00:00+00:00"},
            "etag": "etag-1",
        }]
    }
    monkeypatch.setattr(google_sync_service, "_service", lambda: service)
    assert google_sync_service.pull(db) == 1

    row = db.scalar(select(CalendarEvent).where(CalendarEvent.external_id == "google-1"))
    assert row is not None
    assert row.title == "Remote meeting"
    assert row.source == "google"
    assert row.is_flexible is False
    assert row.external_etag == "etag-1"
    assert row.last_synced_at is not None


def test_google_push_drains_queue_and_records_external_id(db, monkeypatch):
    monkeypatch.setattr(settings, "google_sync_enabled", True)
    start = datetime(2026, 10, 8, 9, tzinfo=timezone.utc)
    event = calendar_service.create_event(db, "Push me", start, start + timedelta(hours=1))
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = {
        "id": "google-2", "etag": "etag-2"
    }
    monkeypatch.setattr(google_sync_service, "_service", lambda: service)

    assert google_sync_service.push(db) == 1
    db.expire_all()
    assert event.external_id == "google-2"
    assert event.external_etag == "etag-2"
    assert event.is_dirty is False
    row = db.scalar(select(SyncQueue).where(SyncQueue.event_id == event.id))
    assert row.status == "done"


def test_google_mirrored_event_is_read_only_locally(db):
    start = datetime(2026, 10, 9, 9, tzinfo=timezone.utc)
    event = calendar_service.create_event(
        db, "Mirrored", start, start + timedelta(hours=1),
        source="google", is_flexible=False,
    )
    with pytest.raises(ValueError, match="read-only"):
        calendar_service.update_event(db, event.id, title="Changed locally")
    with pytest.raises(ValueError, match="read-only"):
        calendar_service.delete_event(db, event.id)
    assert db.get(CalendarEvent, event.id) is not None


def test_queued_delete_receives_remote_id_from_earlier_create(db, monkeypatch):
    monkeypatch.setattr(settings, "google_sync_enabled", True)
    start = datetime(2026, 10, 10, 9, tzinfo=timezone.utc)
    event = calendar_service.create_event(db, "Create then delete", start, start + timedelta(hours=1))
    calendar_service.delete_event(db, event.id)
    service = MagicMock()
    service.events.return_value.insert.return_value.execute.return_value = {
        "id": "google-3", "etag": "etag-3"
    }
    monkeypatch.setattr(google_sync_service, "_service", lambda: service)

    assert google_sync_service.push(db) == 2
    queued_delete = db.scalar(select(SyncQueue).where(SyncQueue.action == "delete"))
    assert queued_delete.external_id == "google-3"
    assert queued_delete.status == "done"
    service.events.return_value.delete.assert_called_once_with(
        calendarId=settings.google_calendar_id, eventId="google-3"
    )


def test_oauth_state_mismatch_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "client")
    monkeypatch.setattr(settings, "google_client_secret", "secret")
    monkeypatch.setattr(google_sync_service, "_oauth_state", "expected")
    with pytest.raises(ValueError, match="state did not match"):
        google_sync_service.exchange_code("code", "wrong")


def test_google_status_and_connect_guards(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "google_token_path", tmp_path / "missing-token.json")
    monkeypatch.setattr(settings, "google_client_id", "")
    monkeypatch.setattr(settings, "google_client_secret", "")

    response = client.get("/api/integrations/google/status")
    assert response.status_code == 200
    assert response.json()["connected"] is False
    assert response.json()["configured"] is False

    authorize = client.get("/api/integrations/google/authorize")
    assert authorize.status_code == 400
    assert "GOOGLE_CLIENT_ID" in authorize.json()["detail"]


# ---------------------------------------------------------------------------
# Still-valid guarantees and API surface
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "", "every:60", "every:1440"])
def test_supported_recurrence_values_are_accepted(db, value):
    row = reminder_service.create_reminder(
        db, "Break", datetime(2026, 10, 5, 9, tzinfo=timezone.utc), value
    )
    assert row.recurrence == (value or None)


@pytest.mark.parametrize(
    "value", ["weekly", "daily", "every:0", "every:abc", "every:10:30", "0 9 * * 1"]
)
def test_unsupported_recurrence_is_rejected_with_clear_explanation(db, value):
    with pytest.raises(ValueError) as exc:
        reminder_service.create_reminder(
            db, "Break", datetime(2026, 10, 5, 9, tzinfo=timezone.utc), value
        )
    message = str(exc.value)
    assert "every:<minutes>" in message
    assert "weekly" in message.lower()
    assert db.query(Reminder).count() == 0


def test_api_rejects_weekly_recurrence_with_supported_format_in_error(client):
    response = client.post(
        "/api/reminders",
        json={
            "title": "Standup",
            "remind_at": "2026-10-05T09:00:00+00:00",
            "recurrence": "weekly",
        },
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "every:<minutes>" in detail
    assert "weekly" in detail.lower()


def test_chat_transcript_contains_only_user_and_assistant_turns(db, client, monkeypatch):
    monkeypatch.setattr(
        api_main,
        "run_agent",
        lambda _db, _messages, model=None: {
            "messages": [AIMessage(content="I found it in your documents.")]
        },
    )
    posted = client.post("/api/chat", json={"message": "Check my contract"})
    assert posted.status_code == 200

    transcript = client.get(f"/api/conversations/{posted.json()['conversation_id']}")
    assert transcript.status_code == 200
    messages = transcript.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "Check my contract"
    assert all(set(m) == {"role", "content", "created_at"} for m in messages)
    assert db.query(Message).count() == 2


def test_openapi_advertises_new_features_and_optional_local_auth(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/documents" in paths
    assert "/api/documents/ask" in paths
    assert any(path.startswith("/api/integrations/google/") for path in paths)
    # Phase 4 optional local auth is exposed when enabled, never forced by default.
    assert "/api/auth/status" in paths
    assert "/api/auth/login" in paths
    assert "/login" not in paths  # HTML login page is explicitly outside the OpenAPI schema
    assert client.get("/api/auth/status").json()["enabled"] is False
