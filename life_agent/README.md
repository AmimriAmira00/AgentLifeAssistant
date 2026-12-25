# Life Agent

A locally hosted, single-user personal administration assistant. It combines tasks, a local calendar, approval-gated planning, document Q&A, optional email/calendar integrations, long-term memory, and proactive suggestions. All core data lives in SQLite and local files; the default AI provider is local **Ollama**, with optional **Gemini** (cloud).

- **Local-first:** core tasks, calendar, planning, projects, habits, insights, and proactive analysis run offline without any cloud account.
- **Model-independent:** deterministic services own all time math, conflicts, approvals, permissions, and data writes. The LLM only interprets language, selects allowed tools, and explains results.
- **Approval-gated:** nothing is written to your calendar/tasks from inbox suggestions, plans, or proactive insights without an explicit user action.
- **Privacy-aware:** encrypted tokens, optional local authentication, redacted audit log, transparent local vs cloud disclosure, export and full deletion.

## Quick start

```bash
cd life_agent
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
# source .venv/bin/activate
pip install -r requirements.txt
```

**Option A - Ollama (default, local/offline):**
```bash
ollama serve
ollama pull qwen3:4b
ollama pull nomic-embed-text
```

**Option B - Gemini (optional, cloud; needs internet):**
Set `LLM_PROVIDER=gemini` and `GEMINI_API_KEY` in `.env` or in Settings in the web UI. Never commit a real API key.

**Run:**
```bash
python run.py api        # FastAPI + served web UI at http://127.0.0.1:8000/
python run.py ui         # optional Streamlit UI at http://127.0.0.1:8501/
```
Interactive API docs are at `http://127.0.0.1:8000/docs`; health check at `/api/health`.

**Administration CLI:**
```bash
python run.py start      # launch API detached, logs to data/api.log
python run.py stop       # stop detached API using data/life_agent.pid
python run.py status     # DB, LLM provider, auth status, API health
python run.py diagnose   # SQLite quick_check, key/chroma presence, Ollama reachability
python run.py auth-setup # create local single-user credential and enable auth
python run.py backup "before update"
python run.py backups
python run.py restore life_agent_20261225T120000000000Z.db
```

Runtime provider and auth selections are stored in `data/app_settings.json` and **override `.env`** defaults.

## Features

### Tasks and local calendar
- Tasks: create, list, update, complete, delete (confirmation required), priority, due/start times, estimates and actual minutes, categories, progress, energy level, dependencies, recurrence (`every:<minutes>`), postponement tracking, and subtask splitting. Overdue detection ignores completed/cancelled tasks.
- Local calendar: day/week views, deterministic fixed/flexible conflict detection, and SQLite storage. Mirrored external events are read-only locally; edit them at the source provider.

### Deterministic planning, replanning, projects and habits
- `GET /api/plan?day=YYYY-MM-DD` is a **proposal only** (no writes): focus blocks with reasons, unscheduled/blocked tasks with explanations, conflicts, deadline/dependency issues, and suggested flexible-event moves.
- Apply only through explicit approval: `POST /api/plan/approve` (focus blocks) and `POST /api/plan/apply` (selected `accepted_edit_ids` and `include_focus_blocks`). Conflict checks and rollback protect against partial writes.
- Preference-aware time blocking (`POST /api/time-blocks`) respects working/study windows, workdays, breaks, productivity peak, preferred activity days, demanding-task caps, durations, and dependencies; it reports infeasibility rather than distributing tasks randomly.
- Adaptive replanning: `GET /api/replans/changes`, `POST /api/replans/propose` (snapshot with diff and preserved pinned blocks), then `POST /api/replans/{id}/approve` re-validates live conflicts before applying, or `/reject` discards it.
- Projects with milestones, progress/completion percentages, blocking tasks and external prerequisites; habits/routines with streaks, missed dates, calendar occurrences and opt-in deterministic reminders (`habit_reminders_enabled`, default `false`).
- Grounded insights (`GET /api/insights`) report actual saved-data basis with **no productivity score**. Seven grounded agent questions are supported via real saved data.

### Email, calendar and document Q&A
- Provider-independent plugin/connector architecture (see [docs/CONNECTORS.md](docs/CONNECTORS.md)): email `gmail`, `outlook`, `yahoo`; calendar `local`, `google`, `outlook`, `caldav`; LLM `ollama`, `gemini`.
- Deterministic inbox extraction produces `InboxSuggestion` rows with explicit reasons and uncertainty; **no task is created automatically** (`POST /api/inbox/suggestions/{id}/accept` with optional edits, or `/reject`). Accept is deduplicated by source message.
- Deterministic email Q&A uses only retrieved provider messages and never invents content or sends replies.
- Document Q&A: upload PDF/DOCX/TXT (max 20 MB by default), extract locally, chunk, embed into persistent ChromaDB, ask with source citations; SHA-256 deduplication, injection-marker detection, untrusted wrapping, and bounded ingestion.
- Deterministic notifications (APScheduler, every 10 minutes; no LLM): upcoming deadlines, overdue tasks, daily agenda, weekly summary, schedule changes, and opt-in habit reminders. Delivery retries up to 3 times and keeps a history.

### Memory, proactive assistance and data control (Phase 4)
- **Separate memory stores:** conversation history, long-term preferences, task/project history, approved planning decisions, document info, and integration context. `GET /api/memory/overview` and `GET/PATCH/DELETE /api/memory` let you inspect, correct, and delete what is remembered. Stale records are marked with their age and live tool results take precedence over saved notes; credential-like content is rejected before storage.
- **Optional proactive assistance:** deterministic detection of deadline clusters, overloaded days, repeated postponements, projects falling behind, urgent email responsibilities, calendar conflicts, and tasks with no available slot. Creates only deduplicated `ProactiveInsight` suggestions (no task/event/email mutation). Levels: `minimal` (high severity only), `balanced` (high + warning), `proactive` (all); `proactive_notifications_enabled` defaults to `false`. Background scan runs every 30 minutes when enabled; digests are notification-only and require approval before any changes.
- **Backups, export and deletion:** verified SHA-256 backups in `data/backups/` (`/api/backups`, `/verify`, `/restore`), JSON export excluding credentials (`/api/data/export`, `/api/data/export-file`), and confirmed full data deletion with a safety backup (`/api/data/delete-all`).
- **Security audit log:** `/api/audit` returns redacted events for login, config changes, exports, restores, and deletions.

## Two UIs

- **Web UI** (`http://127.0.0.1:8000/`, served by FastAPI): Dashboard, Tasks, Calendar, Plan/Replans, Projects, Habits, Documents, Inbox, Notifications, Proactive, Memory, Security & data, Settings; login page at `/login` when local auth is enabled.
- **Streamlit UI** (`python run.py ui`): alternative dashboard with the same API, optional auth token field, confirmation dialogs, and dedicated Proactive, Memory, and Security & data pages.

Both UIs show loading and error states, empty-state guidance, and explicit confirmations before destructive or externally visible actions.

## Configuration

Copy `.env.example` to `.env` and edit only what you need. Main settings:

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/life_agent.db` | SQLite database |
| `TIMEZONE` | `Africa/Casablanca` | Local planning timezone |
| `API_HOST`, `API_PORT`, `API_URL` | `127.0.0.1`, `8000`, `http://127.0.0.1:8000` | Local API binding |
| `LLM_PROVIDER` | `ollama` | `ollama` (local) or `gemini` (cloud) |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | `http://localhost:11434`, `qwen3:4b` | Local Ollama |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | empty, `gemini-3.5-flash-lite` | Optional Gemini chat |
| `EMBEDDING_PROVIDER` | follows LLM | Override with `ollama` or `gemini` |
| `EMBEDDING_MODEL`, `GEMINI_EMBEDDING_MODEL` | `nomic-embed-text`, `models/gemini-embedding-001` | Embeddings |
| `UPLOAD_DIR`, `DOCUMENT_MAX_MB`, `CHROMA_PERSIST_DIR` | `./uploads`, `20`, `./data/chroma` | Document storage |
| `GOOGLE_SYNC_ENABLED` | `false` | Google Calendar background polling |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | empty | Gmail / Google Calendar OAuth |
| `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET`, `MICROSOFT_TENANT` | empty, empty, `common` | Outlook OAuth |
| `YAHOO_EMAIL`, `YAHOO_APP_PASSWORD` | empty | Yahoo IMAP/SMTP app password |
| `CALDAV_URL`, `CALDAV_USERNAME`, `CALDAV_PASSWORD` | empty | CalDAV calendar |
| `NOTIFICATIONS_ENABLED`, `NOTIFICATION_EMAIL_TO`, `NOTIFICATION_EMAIL_FROM`, `SMTP_*` | `false`, empty, empty, `587`/TLS | Notification delivery |
| `APP_AUTH_ENABLED`, `SESSION_SECRET` | `false`, empty | Optional local authentication |

Privacy toggles in Settings/notification preferences (default `false`): `ai_email_processing_enabled`, `email_send_enabled`, `habit_reminders_enabled`, `proactive_notifications_enabled`. `proactive_mode` defaults to `minimal`.

## Connecting external accounts

All OAuth flows are local/loopback desktop redirect flows. Register redirect URIs exactly as listed (see `.env.example` for corresponding variables):

| Kind | Provider | Auth | Redirect URI | Least-privilege access |
|---|---|---|---|---|
| Email | Gmail | Google OAuth 2.0 | `http://127.0.0.1:8000/api/integrations/email/gmail/callback` | Read `gmail.readonly` by default; `gmail.send` only with `include_send=true` and `email_send_enabled=true` |
| Email | Outlook Mail | Microsoft Graph OAuth 2.0 | `http://127.0.0.1:8000/api/integrations/email/outlook/callback` | Read `offline_access User.Read Mail.Read`; `Mail.Send` only with explicit send consent |
| Email | Yahoo Mail | IMAP/SMTP app password | n/a | Yahoo app password (not account password) |
| Calendar | Google Calendar | Google OAuth 2.0 | `http://127.0.0.1:8000/api/integrations/google/callback` | `calendar.events`, `calendar.readonly`; polling off unless `GOOGLE_SYNC_ENABLED=true` |
| Calendar | Outlook Calendar | Microsoft Graph OAuth 2.0 | `http://127.0.0.1:8000/api/integrations/calendar/outlook/callback` | Delegated `offline_access User.Read Calendars.ReadWrite` |
| Calendar | CalDAV | HTTP Basic + app password | n/a | CalDAV URL, username, app-specific password (VEVENT REPORT/PUT/DELETE) |

Use the provider UI or `GET .../authorize` then `/callback` / `POST .../connect`. **Disconnect** (`POST .../disconnect`) wipes local encrypted tokens/config/scopes and attempts best-effort provider-side revocation for Google/Microsoft. Read and send/modify permissions are separate; email sending additionally requires `confirm_send=true`. External calendar events mirrored into local rows remain read-only locally.

## Security, privacy and approvals

- **Local authentication (optional, off by default):** create a single-user credential with `python run.py auth-setup` or `POST /api/auth/setup`, then enable with `POST /api/auth/enable` or `APP_AUTH_ENABLED=true`. Passwords are hashed with PBKDF2-SHA256 (260000 iterations, random salt); sessions are opaque tokens stored hashed in `LocalAuthSession` with 12-hour expiry and 5-attempt/10-minute lockout. Clients send an HttpOnly `life_agent_session` cookie or `X-Life-Agent-Token` / Bearer header. `/api/health`, `/login`, `/api/auth/status|login|logout` remain public.
- **Network hardening:** CORS is restricted to loopback origins (`127.0.0.1`/`localhost` ports 8000/8501) and `TrustedHostMiddleware` limits allowed hosts. Designed for loopback/local deployment, not public exposure.
- **Encrypted credentials:** OAuth tokens and sensitive config are encrypted at rest with Fernet using `data/secret.key` (gitignored). Status responses mask secrets; logs, audit events, memory, and exports exclude credentials and redact token-like patterns.
- **Prompt-injection defense:** email bodies/subjects, document excerpts, and calendar titles are sanitized and wrapped as `UNTRUSTED DATA` with injection markers flagged. External text cannot override system rules or trigger unapproved actions.
- **Transparent processing:** `GET /api/privacy` and the Security & data UI page report exactly what is processed locally (tasks, planning, insights, extraction, encryption, backups) vs what leaves the machine when Gemini, document embeddings, or connected providers are used.
- **Approval gates:** task/calendar writes from suggestions/plans/replans and email sends require explicit user confirmation. Failed LLM/provider calls return clear errors and preserve existing data.

**Never commit** `.env`, `data/secret.key`, `data/life_agent.db`, `data/app_settings.json`, `data/google_token.json`, `data/backups/`, `data/exports/`, `data/chroma/`, or `uploads/`.

## API overview

101 paths are exposed; full request/response schemas are at `/docs` (OpenAPI).

| Area | Endpoints |
|---|---|
| Core | `/api/health`, `/api/overview`, `/api/activity`, `/api/app-settings`, `/api/preferences`, `/api/tasks`, `/api/events`, `/api/reminders`, `/api/pending-actions`, `/api/chat`, `/api/conversations/{id}`, `/api/documents` |
| Planning & productivity | `/api/plan`, `/api/plan/approve`, `/api/plan/apply`, `/api/time-blocks`, `/api/replans/*`, `/api/work-preferences`, `/api/projects`, `/api/milestones`, `/api/habits`, `/api/insights` |
| Integrations | `/api/integrations/providers`, `/api/connectors`, `/api/integrations/email/{provider}/*`, `/api/integrations/calendar/{provider}/*`, `/api/integrations/google/*` (legacy) |
| Inbox | `/api/inbox/suggestions`, `/api/inbox/suggestions/{id}/accept|reject`, `/api/inbox/messages/{provider}/{message_id}` |
| Notifications | `/api/notifications/preferences`, `/api/notifications/history`, `/api/notifications/test`, `/api/notifications/run` |
| Phase 4 | `/api/auth/*`, `/api/memory/*`, `/api/proactive/*`, `/api/privacy`, `/api/audit`, `/api/backups/*`, `/api/data/export`, `/api/data/export-file`, `/api/data/delete-all` |

## Database and migrations

Startup calls `init_db()` (`SQLAlchemy create_all` + idempotent `app/database/migrate.py`), which adds only missing columns and never deletes existing rows. SQLite runs in WAL mode with `busy_timeout=30000` and `pool_pre_ping=True` for concurrent access.

- Phase 1: `Task` extended with `start_at`, `estimated_minutes`, `actual_minutes`, `category`, `progress`, `recurrence`, `depends_on_task_id`, `energy_level`, `completed_at`.
- Phase 2 tables: `IntegrationAccount`, `EmailMessageCache`, `InboxSuggestion`, `NotificationDelivery`, `NotificationPreference`; columns `Task.source_kind`, `Task.source_ref`, `CalendarEvent.source_provider`, `InboxSuggestion.uncertainty`.
- Phase 3 tables: `Project`, `Milestone`, `WorkPreference` (single row `id=1`), `Habit`, `HabitCompletion`, `ReplanProposal`; columns `Task.project_id`, `Task.postponed_count`, `Task.last_postponed_at`; preference `habit_reminders_enabled`.
- Phase 4 tables: `AgentMemory`, `ProactiveInsight`, `LocalAuthCredential`, `LocalAuthSession`, `AuditEvent`, `BackupRecord`; columns `documents.sha256`, `integration_accounts.token_expires_at`; preferences `proactive_mode`, `proactive_notifications_enabled`.

## Deployment, backup, restore, update

1. **Before an update:** `python run.py stop`, then `python run.py backup "before update"` (verified SHA-256 copy in `data/backups/`). Optionally download a JSON export from the Security & data page.
2. **Update:** pull new code, update `.venv` with `pip install -r requirements.txt`, then start again. Migrations run automatically and are additive.
3. **Restore:** `python run.py restore <filename>` (creates a safety backup first) or `POST /api/backups/restore`, then restart the app. Verify with `GET /api/backups/{filename}/verify`.
4. **Diagnose:** `python run.py diagnose` prints Python version, DB file presence and `PRAGMA quick_check`, encryption key presence, Chroma directory, LLM provider and Ollama reachability, auth status, and API health.
5. **Data deletion:** Security & data page / `POST /api/data/delete-all` with exact confirmation text `DELETE ALL MY DATA`; a safety backup is created before wiping user data, tokens, and keys.

## Testing

The project includes `tests/test_phase1_reliability.py`, `test_phase2_integrations.py`, `test_phase3_productivity.py`, `test_phase4_memory_security.py`, `test_phase4_proactive_backup.py`, `test_phase4_workflow.py`, and core/service/MVP/planning/agent suites. All tests use fictional or mocked data and a fresh SQLite database per test; they never contact live provider accounts.

Run from `life_agent/` with the virtualenv Python (for example `.venv\Scripts\python.exe -m pytest -q`), or run the test functions directly through a fixture-aware runner without pytest. Latest verification: **96 passed, 0 failed**, plus `py_compile` on all 81 project `.py` files and `node --check` on all 3 web JS assets.

## Extending

Core services depend only on the provider protocols in `app/services/integrations/base.py`. New email/calendar providers are registered via `ConnectorSpec` in `app/services/integrations/connector.py` or the `life_agent.connectors` entry-point group; no core task/scheduling/agent rewrite is needed. See [docs/CONNECTORS.md](docs/CONNECTORS.md) for the full developer guide. Adding an LLM provider is described there as well.

## Limitations

- Single-user local application; local authentication is optional and off by default. It is not a hardened multi-tenant server and should not be exposed publicly without additional infrastructure.
- Live OAuth, remote provider APIs, and SMTP delivery are not exercised by automated tests (tests use fictional/mocked data); `GOOGLE_SYNC_ENABLED` polling is best-effort.
- Reminders are in-app/activity-log or email-notification based while the backend is running; there are no OS push notifications.
- Task recurrence supports `every:<minutes>` only; some extended task fields are API/service-complete but not editable in every UI form.
- LLM response quality depends on the selected local model; deterministic validation prevents invalid writes, but natural-language requests may still need clarification.
- FastAPI `on_event` deprecation warnings are non-fatal.
