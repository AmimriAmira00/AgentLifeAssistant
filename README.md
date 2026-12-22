# Life Agent

A locally hosted, single-user personal administration assistant built with FastAPI, Streamlit, SQLite/SQLAlchemy, LangGraph, ChromaDB, and Google Calendar's OAuth API. The assistant uses controlled tools for tasks, calendar, planning, documents, and preferences. Chat history and user data persist locally in SQLite.

The LLM provider is configurable:
- **Ollama** (default): fully local/offline, no paid API.
- **Gemini** (optional): Google AI Studio free-tier API for faster responses; requires an API key and internet.

## What this version includes

- **Task management** — create, list, update, complete, prioritize, add deadlines, find overdue items, and split tasks into subtasks.
- **Local calendar** — day/week views, conflict detection, and events stored in `data/life_agent.db`.
- **Approval-gated daily planning** — propose focus blocks and optional moves of flexible local events; nothing is written until the user applies the proposal.
- **Document Q&A** — upload PDF, DOCX, or TXT; extract text locally; embed into persistent local ChromaDB; ask questions with source citations.
- **Google Calendar sync (opt-in)** — authorize a Google account, pull remote events into the local calendar, and push queued local changes.
- **Local assistant** — LangGraph + tool-calling chat with tasks, calendar, planning, documents, and preferences.
- **Activity, reminders, and preferences** — local activity log, interval reminders, and persisted user preferences.
- **Two UIs** — responsive web dashboard and optional Streamlit dashboard, with light/dark themes.

## Architecture

- **Web dashboard** (`app/web/`): served at `/` by FastAPI. No frontend build step or third-party frontend service is required.
- **Streamlit alternative** (`app/ui/dashboard.py`): the earlier dashboard remains available as an optional interface.
- **FastAPI** (`app/api/main.py`, `app/api/routes/`): validated REST endpoints, document upload, Google integration endpoints, and agent orchestration.
- **LangGraph** (`app/agent/graph.py`): agent → tool execution → agent loop, with bounded iterations and persisted user/assistant messages.
- **LLM provider** (`app/services/llm_service.py`): selects Ollama or Gemini from env vars; Ollama remains the default.
- **SQLAlchemy + SQLite**: models in `app/database/models.py`; business services in `app/services/`. `app/database/migrate.py` adds new calendar columns to existing local databases.
- **ChromaDB**: persistent local vector store under `data/chroma/` for document chunks.
- **APScheduler**: interval/one-time reminder jobs and optional Google sync polling, reconstructed from local state on API startup.

## Start on Windows

Requires Python 3.11+ (3.12 recommended).

From `life_agent` in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### Option A — Ollama (default, local/offline)

Install Ollama and pull the models:

```powershell
ollama pull qwen3:4b
ollama pull nomic-embed-text
```

Keep Ollama running, then start the app:

```powershell
python run.py api
```

### Option B — Gemini API (faster, free tier)

1. Create a free API key at https://aistudio.google.com/apikey
2. Copy `.env.example` to `.env` and set:

```env
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
```

`gemini-3.5-flash-lite` is the default because it works with the free tier and supports tool calling. Newer Gemini models require "thought signatures" for tool calls, so `langchain-google-genai>=4` is required (it preserves them).

By default, embeddings follow `LLM_PROVIDER`. That means with Gemini selected, document indexing/search also uses Gemini embeddings (`models/gemini-embedding-001`). If you want Gemini chat but local embeddings, set:

```env
EMBEDDING_PROVIDER=ollama
EMBEDDING_MODEL=nomic-embed-text
```

Then start:

```powershell
python run.py api
```

Open the dashboard at http://127.0.0.1:8000 and API docs at http://127.0.0.1:8000/docs. The optional Streamlit UI can be started separately with `python run.py ui`.

### Switching providers in the UI

You do not need to edit `.env` or restart after setup. Open **Settings → Model provider** in either UI, choose **Ollama** or **Gemini**, enter the API key/model if needed, and click **Save provider settings**. The choice is stored in `data/app_settings.json` and takes effect on the next message. `.env` values are only defaults used before any UI choice is saved.

Shortcut: from the parent folder, `run.bat` creates the virtual environment if needed, installs dependencies, and starts the API dashboard. `run.bat ui` starts Streamlit. Use `run.bat` or `.venv\Scripts\python.exe`.

## Environment variables

See `.env.example` for the full list. Key LLM settings:

| Variable | Default | Description |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama` (local) or `gemini` (Google AI Studio) |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama endpoint |
| `OLLAMA_MODEL` | `qwen3:4b` | Chat model used with Ollama |
| `GEMINI_API_KEY` | empty | Required when `LLM_PROVIDER=gemini` |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini chat model (Flash recommended for speed) |
| `EMBEDDING_PROVIDER` | follows `LLM_PROVIDER` | `ollama` or `gemini` for document embeddings |
| `EMBEDDING_MODEL` | `nomic-embed-text` | Ollama embedding model |
| `GEMINI_EMBEDDING_MODEL` | `models/gemini-embedding-001` | Gemini embedding model |

## Document Q&A

1. Open **Documents** in the web dashboard (or the Documents tab in Streamlit).
2. Upload a `.pdf`, `.docx`, or `.txt` file up to `DOCUMENT_MAX_MB` (default 20 MB).
3. The backend extracts text, splits it into overlapping chunks, embeds them with the configured embedding provider, and stores them in the local ChromaDB collection.
4. Ask a question in the Documents view or through the assistant. Answers cite sources as `[filename · chunk N]`; if no excerpt supports an answer, the assistant says so.

The agent exposes a `search_documents` tool backed by the same service. Deleting a document creates a pending action and is performed only after confirmation.

Vector dimensions differ between embedding providers (Ollama `nomic-embed-text` = 768, Gemini `gemini-embedding-001` = 3072). If you switch providers in **Settings** after indexing files, choose **Re-index** on the Documents page (or `POST /api/documents/reindex`) to rebuild the local Chroma collection with the new model. Your original uploaded files are kept; only the vectors are regenerated.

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

## Current limitations

These limits remain intentional in this version:

- No app-level authentication, user accounts, or multi-user isolation. The default host is `127.0.0.1`; do not expose the service to untrusted networks.
- No OS push notifications. Reminder recurrence supports empty (one-time) or `every:<minutes>` only; `every:1440` is daily. Weekly/cron rules are rejected. Due reminders appear in the local Activity log and dashboard while the backend is running.
- No Outlook, CalDAV, or other calendar providers. Only Google Calendar is supported.
- Google-mirrored events cannot be moved by the planner; only flexible local events can be edited through plan approval.
- Conversation history stores user and assistant turns only. Internal tool calls and results are executed but not shown in the transcript.
- Document extraction covers PDF, DOCX, and TXT only. Scanned PDFs need OCR outside this app; encrypted files are not supported.
- Gemini mode sends prompts/tool context to Google; use Ollama when you need fully local/offline operation.

## Tests

```powershell
python -m pytest -q
```

Core tests use mocked models/fake embeddings/mocked Google service; they do not need a running Ollama server, Gemini key, or Google credentials.
