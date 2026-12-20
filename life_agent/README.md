# Life Agent

A locally hosted, single-user personal administration assistant built with FastAPI, Streamlit, SQLite/SQLAlchemy, LangGraph, Ollama, ChromaDB, and Google Calendar's OAuth API. The LLM can call a controlled set of task, calendar, planning, document, and preference tools; tool results are fed back into the graph before a final answer. Chat history and user data persist in SQLite. No paid LLM API is used.

## What this version includes

- **Task management** — create, list, update, complete, prioritize, add deadlines, find overdue items, and split tasks into subtasks.
- **Local calendar** — day/week views, conflict detection, and events stored in `data/life_agent.db`.
- **Approval-gated daily planning** — propose focus blocks and optional moves of flexible local events; nothing is written until the user applies the proposal.
- **Document Q&A** — upload PDF, DOCX, or TXT; extract text locally; embed it with Ollama into persistent ChromaDB; ask questions with source citations.
- **Google Calendar sync (opt-in)** — authorize a Google account, pull remote events into the local calendar, and push queued local changes.
- **Local assistant** — Ollama-backed chat with controlled tools for tasks, calendar, planning, documents, and preferences.
- **Activity, reminders, and preferences** — local activity log, interval reminders, and persisted user preferences.
- **Two UIs** — responsive web dashboard and optional Streamlit dashboard, with light/dark themes.

## Architecture

- **Web dashboard** (`app/web/`): served at `/` by FastAPI. No frontend build step or third-party frontend service is required.
- **Streamlit alternative** (`app/ui/dashboard.py`): the earlier dashboard remains available as an optional interface.
- **FastAPI** (`app/api/main.py`, `app/api/routes/`): validated REST endpoints, document upload, Google integration endpoints, and agent orchestration.
- **LangGraph** (`app/agent/graph.py`): agent → tool execution → agent loop, with bounded iterations and persisted user/assistant messages.
- **SQLAlchemy + SQLite**: models in `app/database/models.py`; business services in `app/services/`. `app/database/migrate.py` adds new calendar columns to existing local databases.
- **Ollama**: local `qwen3:4b` for chat and `nomic-embed-text` for document embeddings.
- **ChromaDB**: persistent local vector store under `data/chroma/` for document chunks.
- **APScheduler**: interval/one-time reminder jobs and optional Google sync polling, reconstructed from local state on API startup.

## Start on Windows

Requires Python 3.11+ (3.12 recommended) and Ollama. From `life_agent` in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
ollama pull qwen3:4b
ollama pull nomic-embed-text
```

Keep Ollama running, then start the app:

```powershell
python run.py api
```

Open the dashboard at http://127.0.0.1:8000 and API docs at http://127.0.0.1:8000/docs. The optional Streamlit UI can be started separately with `python run.py ui`.

Shortcut: from the parent folder, `run.bat` creates the virtual environment if needed, installs dependencies, and starts the API dashboard. `run.bat ui` starts Streamlit. Use `run.bat` or `.venv\Scripts\python.exe`; plain `py run.py` uses the system Python and may lack dependencies.

Copy `.env.example` to `.env` to change local paths, models, or Google OAuth settings.

## Document Q&A

1. Open **Documents** in the web dashboard (or the Documents tab in Streamlit).
2. Upload a `.pdf`, `.docx`, or `.txt` file up to `DOCUMENT_MAX_MB` (default 20 MB).
3. The backend extracts text, splits it into overlapping chunks, embeds them with `EMBEDDING_MODEL`, and stores them in the local ChromaDB collection.
4. Ask a question in the Documents view or through the assistant. Answers cite sources as `[filename · chunk N]`; if no excerpt supports an answer, the assistant says so.

The agent exposes a `search_documents` tool backed by the same service. Deleting a document creates a pending action and is performed only after confirmation.

## Daily planning and event edits

`GET /api/plan` is always read-only. It returns suggested focus blocks and a `proposed_edits` list containing before/after times for flexible local events.

- Only local events marked flexible are eligible to move. Google-mirrored events are read-only locally and are never proposed for edits.
- Check the edits you want in the Daily plan view, then choose **Apply checked changes**. The backend recomputes the proposal, rejects unknown edit IDs, then moves the accepted events and creates focus blocks in one transaction.
- If any conflict appears, the whole batch rolls back.
- `POST /api/plan/approve` remains available for focus blocks only. Re-applying an already-applied day saves nothing.
- Approved focus blocks are local-only; they are not pushed to Google Calendar.

Use the **Movable/Fixed** control on a calendar event to change whether the planner may propose moving it.

## Google Calendar sync

This is an opt-in, single-user integration. The app itself still has no login or accounts.

1. In Google Cloud Console, create an OAuth client of type **Desktop app**.
2. Add `http://127.0.0.1:8000/api/integrations/google/callback` as an authorized redirect URI.
3. Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `.env` and restart the API. Optionally set `GOOGLE_SYNC_ENABLED=true` for background polling every `GOOGLE_SYNC_POLL_SECONDS`.
4. In **Settings**, choose **Connect**, complete Google's consent screen in the opened tab, then use **Sync now** as needed.

Behavior:

- Local creates, updates, and deletes are queued and pushed to Google while sync is enabled.
- Remote events are mirrored into the local calendar keyed by Google event ID; Google-mirrored events are read-only locally.
- Manual `POST /api/integrations/google/sync` works even when background polling is disabled.
- `GET /api/integrations/google/status` reports configuration and connection state. **Disconnect** removes the local token file only; it does not delete events in Google Calendar.

## Current limitations

These limits remain intentional in this version:

- No app-level authentication, user accounts, or multi-user isolation. The default host is `127.0.0.1`; do not expose the service to untrusted networks.
- No OS push notifications. Reminder recurrence supports empty (one-time) or `every:<minutes>` only; `every:1440` is daily. Weekly/cron rules are rejected. Due reminders appear in the local Activity log and dashboard while the backend is running.
- No Outlook, CalDAV, or other calendar providers. Only Google Calendar is supported.
- Google-mirrored events cannot be moved by the planner; only flexible local events can be edited through plan approval.
- Conversation history stores user and assistant turns only. Internal tool calls and results are executed but not shown in the transcript.
- Document extraction covers PDF, DOCX, and TXT only. Scanned PDFs need OCR outside this app; encrypted files are not supported.

## Tests

```powershell
python -m pytest -q
```

Core tests use a mocked LLM, fake embeddings/vector store, and mocked Google service; they do not need a running Ollama server or Google credentials. `tests/test_agent.py` verifies that LangGraph invokes a tool, observes its result, and returns a follow-up answer. Real Ollama and Google connectivity should be checked by using the app.

## Manual setup checklist

- Install Python 3.11+ and Ollama.
- Install dependencies from `requirements.txt`.
- Download `qwen3:4b` and `nomic-embed-text`.
- For Google sync only: create OAuth credentials, configure the redirect URI, and set the two `GOOGLE_*` variables in `.env`.

After setup, core use does not require an internet connection; Google sync does.
