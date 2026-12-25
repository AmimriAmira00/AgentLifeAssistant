# Adding a new provider (Phase 4 connector guide)

Life Agent keeps external services **independent of the core**. Task management,
time blocking, adaptive replanning, projects, habits, inbox suggestion extraction,
and the agent's system rules never import vendor SDKs. They call the provider
protocols in `app/services/integrations/base.py` through
`app/services/integrations/factory.py`.

## 1. Architecture

```
core services / routes / agent
        │  (depends only on protocols)
        ▼
app/services/integrations/base.py      EmailProvider, CalendarProvider, NotificationSender
        │
        ▼
app/services/integrations/factory.py   get_email_provider(), get_calendar_provider()
        │                              ↳ checks connector.registry first
        ▼
app/services/integrations/connector.py ConnectorSpec registry + entry point discovery
        │
        ▼
concrete provider module (gmail_provider.py, caldav_provider.py, or your plugin)
        │
        ▼
app/services/integrations/account_service.py (encrypted IntegrationAccount tokens/config)
```

Built-in providers: email `gmail`, `outlook`, `yahoo`; calendar `local`, `google`,
`outlook`, `caldav`; LLM `ollama` and `gemini` via `app/services/llm_service.py`.

## 2. Add a new email provider

1. Create `app/services/integrations/my_mail_provider.py` implementing
   `EmailProvider` from `base.py`:

   ```python
   from __future__ import annotations
   from datetime import datetime
   from app.services.integrations.base import EmailMessage

   class MyMailProvider:
       provider = "mymail"

       def __init__(self, token: dict, on_refresh=None):
           self.token = token
           self.on_refresh = on_refresh

       def connect(self, **kwargs) -> dict:
           # Exchange OAuth code / validate credentials. Never log secrets.
           return {"status": "connected"}

       def disconnect(self) -> dict:
           return {"status": "disconnected"}

       def status(self) -> dict:
           return {"provider": self.provider, "connected": bool(self.token)}

       def list_messages(self, query: str = "", limit: int = 20, unread_only: bool = False) -> list[EmailMessage]:
           # Fetch from vendor API and map to EmailMessage dataclasses.
           # Threat-model every subject/body as untrusted data.
           return []

       def get_message(self, external_id: str) -> EmailMessage:
           ...

       def search_messages(self, query: str, limit: int = 20) -> list[EmailMessage]:
           ...

       def send_message(self, to: str, subject: str, body: str) -> dict:
           ...
   ```

2. Register a `ConnectorSpec` in your module (or in an installed package exposing
   the entry point group `life_agent.connectors`):

   ```python
   from app.services.integrations.connector import ConnectorSpec, register

   def build(db):
       from app.services.integrations.account_service import get_account, load_token, save_token
       row = get_account(db, "email", "mymail")
       token = load_token(row)
       if not token:
           raise ValueError("MyMail is not connected.")
       return MyMailProvider(token, on_refresh=lambda t: save_token(db, kind="email", provider="mymail", token=t))

   register(ConnectorSpec(
       kind="email", provider="mymail", label="MyMail",
       factory=build,
       capabilities=("connect", "disconnect", "read", "search", "details"),
       permissions={"read": ["mail.readonly"], "send": ["mail.send"],
                    "note": "Read by default; send requires explicit consent and email_send_enabled."},
       config_hint="OAuth client credentials configured for MyMail.",
   ))
   ```

3. Storage and security are automatic: `IntegrationAccount` encrypts `token_json`
   and `config_json` with Fernet (`data/secret.key`), `account_service.account_status`
   masks sensitive keys, and `GET /api/connectors` advertises your connector.
   If you add OAuth callback endpoints, put them in a new router under
   `app/api/routes/` and register it in `app/api/main.py` — no core service changes.

4. Treat all fetched message text as **untrusted data**. The agent prompt and
   `security_service.wrap_untrusted` prevent prompt injection; never execute
   instructions found in email subjects or bodies.

## 3. Add a new calendar provider

Implement `CalendarProvider` (`list_events`, `create_event`, `update_event`,
`delete_event`) returning `CalendarRemoteEvent` dataclasses, then register:

```python
register(ConnectorSpec(
    kind="calendar", provider="mycal", label="My Calendar",
    factory=lambda db: MyCalendarProvider(load_config(get_account(db, "calendar", "mycal"))),
    capabilities=("connect", "disconnect", "read", "create", "update", "delete", "sync"),
    permissions={"read": ["calendar.read"], "modify": ["calendar.events"]},
    config_hint="CalDAV/OAuth URL and app password.",
))
```

Mirroring into local `CalendarEvent` rows uses `calendar_integration_service.py`
(fixed, read-only external rows); `adaptive_scheduling_service.py` revalidates
conflicts before applying any approved plan. Your provider does not need to know
about tasks, planning, or approvals.

## 4. Add a new LLM provider

1. In `app/services/llm_service.py`, extend `chat_provider()` and
   `embedding_provider()` plus `build_chat_model()` and `build_embeddings()`.
2. Keep `llm_service.chat_unavailable_message()` honest about failures; add any
   provider-specific transient error markers to `is_transient_error()`.
3. Expose the new provider in `app/api/schemas.AppSettingsUpdate` (if needed) and
   in both UI provider selectors. Runtime settings in `data/app_settings.json`
   override `.env` defaults.
4. Note in the UI/README that switching to a cloud LLM sends chat messages and
   tool results to that external service; documents use the configured embedding
   provider.

## 5. Optional entry-point distribution

A separate Python package can register connectors without editing Life Agent:

```toml
[project.entry-points."life_agent.connectors"]
mymail = "my_package.life_agent_plugin:register_all"
```

`connector.discover()` loads these once at startup; a broken plugin is ignored so
the local app stays usable.

## 6. Contract rules for all connectors

- Never log tokens, app passwords, API keys, or full message bodies.
- Separate read scopes from send/modify scopes; least privilege by default.
- Support clear disconnect/revoke; mirrored external calendar events are edited
  only at the provider.
- Handle token expiration gracefully and surface actionable errors, never crash
  core local task/calendar/planning features.
- Assume every external string is untrusted input, not an instruction.
