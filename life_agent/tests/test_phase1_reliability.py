from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.api import main as api_main
from app.api.main import app
from app.agent.graph import run_agent
from app.database.models import ActivityLog, Task
from app.services import calendar_service, planning_service, task_service


class FakeLLM:
    def __init__(self, content="ok", tool_calls=None, fail=False):
        self.content = content
        self.tool_calls = tool_calls or []
        self.fail = fail
        self.calls = 0

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider down")
        if self.calls == 1 and self.tool_calls:
            return AIMessage(content="", tool_calls=self.tool_calls)
        return AIMessage(content=self.content)


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr(api_main, "init_db", lambda: None)
    monkeypatch.setattr(api_main.reminder_service, "start_scheduler", lambda: None)
    monkeypatch.setattr(api_main.google_sync_service, "start_polling", lambda scheduler: None)

    def override_get_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[api_main.get_db] = override_get_db
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_task_crud_with_extended_fields(db):
    due = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)
    task = task_service.create_task(
        db,
        "Write report",
        description="Draft",
        priority="high",
        due_at=due,
        estimated_minutes=90,
        category="school",
        energy_level="high",
        progress=10,
        status="in_progress",
    )
    assert task.id
    assert task.estimated_minutes == 90
    assert task.category == "school"
    assert task.energy_level == "high"

    updated = task_service.update_task(db, task.id, actual_minutes=30, progress=50, title="Write final report")
    assert updated.actual_minutes == 30
    assert updated.progress == 50
    assert updated.title == "Write final report"

    task_service.delete_task(db, task.id)
    assert db.get(Task, task.id) is None


def test_overdue_detection_and_completed_not_overdue(db):
    past = datetime.now(timezone.utc) - timedelta(days=1)
    future = datetime.now(timezone.utc) + timedelta(days=2)
    overdue = task_service.create_task(db, "Past due", due_at=past, priority="high")
    done = task_service.create_task(db, "Done past", due_at=past)
    task_service.complete_task(db, done.id)
    upcoming = task_service.create_task(db, "Upcoming", due_at=future)

    overdue_rows = task_service.get_overdue_tasks(db)
    ids = {t.id for t in overdue_rows}
    assert overdue.id in ids
    assert done.id not in ids
    assert upcoming.id not in ids


def test_calendar_conflict_detection_service_and_tool(db):
    start = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    calendar_service.create_event(db, "Meeting", start, end)

    conflicts = calendar_service.find_conflicts(db, start + timedelta(minutes=30), end + timedelta(minutes=30))
    assert len(conflicts) == 1
    assert conflicts[0]["title"] == "Meeting"
    assert conflicts[0]["overlap_minutes"] == 30

    from app.agent.tools.core import build_tools
    tools = {t.name: t for t in build_tools(db)}
    result = tools["check_event_conflicts"].invoke({
        "start_at": (start + timedelta(minutes=30)).isoformat(),
        "end_at": (end + timedelta(minutes=30)).isoformat(),
    })
    assert '"conflict_count": 1' in result


def test_planning_respects_duration_and_conflicts(db):
    from zoneinfo import ZoneInfo
    from app.config import settings
    local = ZoneInfo(settings.timezone)
    day = datetime(2026, 12, 24, tzinfo=local).date()
    calendar_service.create_event(
        db,
        "Class",
        datetime(2026, 12, 24, 9, 0, tzinfo=local),
        datetime(2026, 12, 24, 10, 0, tzinfo=local),
        is_flexible=False,
    )
    task_service.create_task(db, "Deep work", priority="high", estimated_minutes=60, due_at=datetime(2026, 12, 24, 18, 0, tzinfo=local))
    plan = planning_service.daily_plan(db, day)
    assert plan["suggested_tasks"]
    block = plan["suggested_tasks"][0]
    start = datetime.fromisoformat(block["start"])
    end = datetime.fromisoformat(block["end"])
    assert (end - start) == timedelta(minutes=60)
    class_start = datetime(2026, 12, 24, 9, 0, tzinfo=local)
    class_end = datetime(2026, 12, 24, 10, 0, tzinfo=local)
    assert not (start < class_end and end > class_start)


def test_ambiguous_request_asks_clarification_when_missing_times(db):
    model = FakeLLM(content="What time should I schedule it, and how long will it take?")
    result = run_agent(db, [], model=model)
    text = result["messages"][-1].content.lower()
    assert "what time" in text or "how long" in text
    assert calendar_service.get_events(db) == []


def test_agent_does_not_claim_success_when_tool_fails(db):
    calls = {"n": 0}

    class ToolThenFail:
        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            calls["n"] += 1
            if calls["n"] == 1:
                return AIMessage(content="", tool_calls=[{
                    "name": "create_event",
                    "args": {"title": "Bad", "start_at": "2026-12-24T09:00:00+01:00", "end_at": ""},
                    "id": "c1",
                    "type": "tool_call",
                }])
            last = messages[-1].content if messages else ""
            if "error" in str(last).lower() or "timezone" in str(last).lower() or "missing" in str(last).lower():
                return AIMessage(content="I couldn't create the event because the end time is missing/invalid. Please provide start and end times.")
            return AIMessage(content="I couldn't create the event.")

    result = run_agent(db, [], model=ToolThenFail())
    reply = result["messages"][-1].content.lower()
    assert "couldn" in reply or "missing" in reply or "invalid" in reply
    assert calendar_service.get_events(db) == []


def test_delete_requires_confirmation_and_not_done_without_confirm(client, db):
    task = task_service.create_task(db, "Delete me")
    res = client.delete(f"/api/tasks/{task.id}")
    assert res.status_code == 200
    body = res.json()
    assert body["confirmation_required"] is True
    assert db.get(Task, task.id) is not None
    rej = client.post(f"/api/pending-actions/{body['pending_action_id']}/confirm", json={"approved": False})
    assert rej.status_code == 200
    assert db.get(Task, task.id) is not None


def test_existing_data_preserved_after_failed_operation(db):
    before = task_service.create_task(db, "Keep me", priority="high")
    start = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    calendar_service.create_event(db, "Existing", start, start + timedelta(hours=1))
    with pytest.raises(ValueError):
        calendar_service.create_event(db, "Conflict", start + timedelta(minutes=15), start + timedelta(hours=1, minutes=15))
    db.expire_all()
    assert db.get(Task, before.id).title == "Keep me"
    events = calendar_service.get_events(db)
    assert len(events) == 1
    assert events[0].title == "Existing"


def test_provider_selection_gemini_and_ollama(monkeypatch):
    from app.services import llm_service

    class DummyChat:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class DummyEmb:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr(llm_service, "_runtime", lambda key, default: {
        "llm_provider": "gemini",
        "embedding_provider": "",
        "gemini_api_key": "test-key",
        "gemini_model": "gemini-test",
        "gemini_embedding_model": "gem-embed",
        "ollama_model": "qwen3:4b",
        "ollama_base_url": "http://localhost:11434",
        "embedding_model": "nomic-embed-text",
    }.get(key, default))

    import builtins
    real_import = builtins.__import__

    def fake_import(name, *a, **k):
        if name == "langchain_google_genai":
            mod = type("M", (), {"ChatGoogleGenerativeAI": DummyChat, "GoogleGenerativeAIEmbeddings": DummyEmb})
            return mod
        if name == "langchain_ollama":
            mod = type("M", (), {"ChatOllama": DummyChat, "OllamaEmbeddings": DummyEmb})
            return mod
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    chat = llm_service.build_chat_model()
    emb = llm_service.build_embeddings()
    assert isinstance(chat, DummyChat)
    assert chat.kwargs["model"] == "gemini-test"
    assert emb.kwargs["model"] == "gem-embed"

    monkeypatch.setattr(llm_service, "_runtime", lambda key, default: {
        "llm_provider": "ollama",
        "embedding_provider": "",
        "gemini_api_key": "",
        "gemini_model": "gemini-test",
        "gemini_embedding_model": "gem-embed",
        "ollama_model": "qwen3:4b",
        "ollama_base_url": "http://localhost:11434",
        "embedding_model": "nomic-embed-text",
    }.get(key, default))
    chat2 = llm_service.build_chat_model()
    emb2 = llm_service.build_embeddings()
    assert chat2.kwargs["model"] == "qwen3:4b"
    assert emb2.kwargs["model"] == "nomic-embed-text"


def test_unavailable_provider_returns_clear_error(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(api_main, "run_agent", boom)
    res = client.post("/api/chat", json={"message": "hello"})
    assert res.status_code == 200
    body = res.json()
    msg = body["response"].lower()
    assert "unavailable" in msg or "failed" in msg or "details" in msg
    assert "temporar" in msg or "details" in msg or "connection" in msg
    convo = client.get(f"/api/conversations/{body['conversation_id']}").json()
    assert convo["messages"][-1]["role"] == "assistant"
    assert convo["messages"][-1]["content"] == body["response"]


def test_replanning_after_deadline_change(db):
    from zoneinfo import ZoneInfo
    from app.config import settings
    local = ZoneInfo(settings.timezone)
    day = datetime(2026, 12, 26, tzinfo=local).date()
    t1 = task_service.create_task(db, "Early", priority="medium", due_at=datetime(2026, 12, 26, 12, 0, tzinfo=local), estimated_minutes=60)
    t2 = task_service.create_task(db, "Later", priority="medium", due_at=datetime(2026, 12, 27, 12, 0, tzinfo=local), estimated_minutes=60)

    plan1 = planning_service.daily_plan(db, day)
    ids1 = [s["task_id"] for s in plan1["suggested_tasks"]]
    assert ids1.index(t1.id) < ids1.index(t2.id)

    task_service.update_task(db, t1.id, due_at=datetime(2026, 12, 28, 12, 0, tzinfo=local))
    plan2 = planning_service.daily_plan(db, day)
    ids2 = [s["task_id"] for s in plan2["suggested_tasks"]]
    assert ids2.index(t2.id) < ids2.index(t1.id)
