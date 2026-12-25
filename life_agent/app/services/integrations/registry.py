from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.services.integrations.account_service import (
    SUPPORTED_CALENDAR,
    SUPPORTED_EMAIL,
    account_status,
    disconnect_account,
    get_account,
    load_config,
    load_token,
    set_status,
    store_token,
    upsert_account,
)


@dataclass
class ProviderInfo:
    kind: str
    provider: str
    label: str
    capabilities: list[str]
    configured: bool
    config_hint: str | None = None


def _google_calendar_configured() -> bool:
    from app.services import google_sync_service

    return google_sync_service.is_configured()


def _gmail_configured() -> bool:
    from app.config import settings

    return bool(settings.google_client_id and settings.google_client_secret)


def _outlook_configured() -> bool:
    from app.config import settings

    # client_secret optional for some public-client flows, but keep simple/clear
    return bool(settings.microsoft_client_id and settings.microsoft_mail_redirect_uri and settings.microsoft_calendar_redirect_uri)


def _yahoo_configured(row_config: dict[str, Any]) -> bool:
    from app.config import settings

    email = row_config.get("email") or settings.yahoo_email
    app_password = row_config.get("app_password") or settings.yahoo_app_password
    return bool(email and app_password)


def _caldav_configured(row_config: dict[str, Any]) -> bool:
    from app.config import settings

    url = row_config.get("url") or settings.caldav_url
    username = row_config.get("username") or settings.caldav_username
    password = row_config.get("password") or settings.caldav_password
    return bool(url and username and password)


PERMISSIONS = {
    "email": {
        "gmail": {
            "read": ["https://www.googleapis.com/auth/gmail.readonly"],
            "send": ["https://www.googleapis.com/auth/gmail.send"],
            "note": "Read scopes are requested by default. Send scope requires explicit reconnect with include_send=true and Settings email_send_enabled=true.",
        },
        "outlook": {
            "read": ["offline_access", "User.Read", "Mail.Read"],
            "send": ["Mail.Send"],
            "note": "Read scopes are requested by default. Send scope requires explicit reconnect with include_send=true and Settings email_send_enabled=true.",
        },
        "yahoo": {
            "read": ["IMAP (read)"],
            "send": ["SMTP (send)"],
            "note": "Uses an app password (never the account password), stored encrypted locally.",
        },
    },
    "calendar": {
        "google": {
            "read": ["https://www.googleapis.com/auth/calendar.readonly"],
            "modify": ["https://www.googleapis.com/auth/calendar.events"],
            "note": "Existing Google Calendar OAuth flow; local mirrored events are read-only.",
        },
        "outlook": {
            "read": ["offline_access", "User.Read", "Calendars.Read"],
            "modify": ["Calendars.ReadWrite"],
            "note": "Microsoft Graph delegated scopes.",
        },
        "caldav": {
            "read": ["CalDAV REPORT"],
            "modify": ["CalDAV PUT/DELETE"],
            "note": "Uses CalDAV URL, username and app password stored encrypted locally.",
        },
        "local": {"read": ["local DB"], "modify": ["local DB"], "note": "Always available; no external permissions."},
    },
}


def email_provider_infos(db: Session) -> list[dict[str, Any]]:
    infos = []
    for provider, label, caps in [
        ("gmail", "Gmail", ["connect", "disconnect", "read", "search", "details", "send"]),
        ("outlook", "Outlook Mail", ["connect", "disconnect", "read", "search", "details", "send"]),
        ("yahoo", "Yahoo Mail", ["connect", "disconnect", "read", "search", "details", "send"]),
    ]:
        row = get_account(db, "email", provider)
        cfg = load_config(row)
        configured = {
            "gmail": _gmail_configured(),
            "outlook": _outlook_configured(),
            "yahoo": _yahoo_configured(cfg),
        }[provider]
        status = account_status(row, kind="email", provider=provider)
        status.update({"label": label, "capabilities": caps, "configured": configured, "permissions": PERMISSIONS["email"][provider]})
        if provider == "yahoo":
            status["config_hint"] = "Requires Yahoo app password + IMAP/SMTP enabled."
        if provider == "gmail":
            status["config_hint"] = "Uses Google OAuth (Gmail scopes)."
        if provider == "outlook":
            status["config_hint"] = "Uses Microsoft Graph OAuth."
        infos.append(status)
    from app.services.integrations import connector
    for spec in connector.list_specs("email"):
        row = get_account(db, "email", spec.provider)
        status = account_status(row, kind="email", provider=spec.provider)
        status.update({
            "label": spec.label, "capabilities": list(spec.capabilities),
            "configured": bool(spec.is_configured()) if spec.is_configured else True,
            "permissions": spec.permissions, "config_hint": spec.config_hint,
            "external_connector": True,
        })
        infos.append(status)
    return infos


def calendar_provider_infos(db: Session) -> list[dict[str, Any]]:
    infos = []
    for provider, label, caps in [
        ("local", "Local calendar", ["read", "create", "update", "delete", "availability", "conflicts"]),
        ("google", "Google Calendar", ["connect", "disconnect", "read", "create", "update", "delete", "sync"]),
        ("outlook", "Outlook Calendar", ["connect", "disconnect", "read", "create", "update", "delete", "sync"]),
        ("caldav", "CalDAV calendar", ["connect", "disconnect", "read", "create", "update", "delete", "sync"]),
    ]:
        if provider == "local":
            infos.append({
                "kind": "calendar", "provider": "local", "label": label, "capabilities": caps,
                "configured": True, "connected": True, "status": "connected", "account_email": None,
                "scopes": [], "config": {}, "last_sync_at": None, "last_error": None, "permissions": PERMISSIONS["calendar"]["local"],
                "config_hint": "Stored locally in SQLite.",
            })
            continue
        row = get_account(db, "calendar", provider)
        cfg = load_config(row)
        configured = {
            "google": _google_calendar_configured(),
            "outlook": _outlook_configured(),
            "caldav": _caldav_configured(cfg),
        }[provider]
        status = account_status(row, kind="calendar", provider=provider)
        if provider == "google":
            # Source of truth for connection remains existing Google token/service.
            try:
                from app.services import google_sync_service
                gs = google_sync_service.status()
                status["connected"] = bool(gs.get("connected"))
                status["status"] = "connected" if gs.get("connected") else status.get("status", "disconnected")
                status["config"] = {**status.get("config", {}), "calendar_id": gs.get("calendar_id"), "redirect_uri": gs.get("redirect_uri")}
            except Exception:
                pass
            status["config_hint"] = "Uses existing Google OAuth/calendar integration."
        elif provider == "outlook":
            status["config_hint"] = "Uses Microsoft Graph OAuth."
        else:
            status["config_hint"] = "CalDAV URL/username/app-password (e.g. Apple iCloud)."
        status.update({"label": label, "capabilities": caps, "configured": configured, "permissions": PERMISSIONS["calendar"][provider]})
        infos.append(status)
    from app.services.integrations import connector
    for spec in connector.list_specs("calendar"):
        row = get_account(db, "calendar", spec.provider)
        status = account_status(row, kind="calendar", provider=spec.provider)
        status.update({
            "label": spec.label, "capabilities": list(spec.capabilities),
            "configured": bool(spec.is_configured()) if spec.is_configured else True,
            "permissions": spec.permissions, "config_hint": spec.config_hint,
            "external_connector": True,
        })
        infos.append(status)
    return infos


def get_provider_status(db: Session, kind: str, provider: str) -> dict[str, Any]:
    from app.services.integrations import connector
    if kind == "email":
        infos = {i["provider"]: i for i in email_provider_infos(db)}
        if provider not in infos:
            raise ValueError("Unsupported email provider.")
        return infos[provider]
    if kind == "calendar":
        infos = {i["provider"]: i for i in calendar_provider_infos(db)}
        if provider not in infos:
            raise ValueError("Unsupported calendar provider.")
        return infos[provider]
    raise ValueError("Unsupported integration kind.")


def list_all_status(db: Session) -> dict[str, Any]:
    return {
        "email": email_provider_infos(db),
        "calendar": calendar_provider_infos(db),
        "notes": {
            "local_first": True,
            "mix_and_match": True,
            "email_send_requires_permission": True,
            "ai_email_warning": "If AI email analysis is enabled, selected email content may be sent to the configured LLM provider.",
        },
    }
