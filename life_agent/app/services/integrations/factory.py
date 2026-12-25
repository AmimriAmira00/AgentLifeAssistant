"""Provider factories (provider-independent selection)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.config import settings
from app.services.integrations.account_service import get_account, load_config, load_token, save_token
from app.services.integrations.gmail_provider import GmailProvider
from app.services.integrations.outlook_calendar_provider import OutlookCalendarProvider
from app.services.integrations.outlook_provider import OutlookMailProvider
from app.services.integrations.yahoo_provider import YahooMailProvider
from app.services.integrations.google_calendar_provider import GoogleCalendarProvider


def get_email_provider(provider: str, db: Session):
    provider = (provider or "").strip().lower()
    from app.services.integrations import connector
    plugin = connector.get("email", provider)
    if plugin is not None:
        return plugin.factory(db)
    row = get_account(db, "email", provider)
    if provider == "gmail":
        token = load_token(row)
        if not token:
            raise ValueError("Gmail is not connected.")
        return GmailProvider(token, on_refresh=lambda new_token: save_token(db, kind="email", provider="gmail", token=new_token))
    if provider == "outlook":
        token = load_token(row)
        if not token:
            raise ValueError("Outlook mail is not connected.")
        return OutlookMailProvider(token, client_id=settings.microsoft_client_id, client_secret=settings.microsoft_client_secret, tenant=settings.microsoft_tenant, on_refresh=lambda new_token: save_token(db, kind="email", provider="outlook", token=new_token))
    if provider == "yahoo":
        cfg = load_config(row)
        email_address = cfg.get("email") or settings.yahoo_email
        app_password = cfg.get("app_password") or settings.yahoo_app_password
        if not (email_address and app_password):
            raise ValueError("Yahoo Mail is not configured.")
        return YahooMailProvider(
            email_address=email_address,
            app_password=app_password,
            imap_host=cfg.get("imap_host") or settings.yahoo_imap_host,
            imap_port=int(cfg.get("imap_port") or settings.yahoo_imap_port),
            smtp_host=cfg.get("smtp_host") or settings.yahoo_smtp_host,
            smtp_port=int(cfg.get("smtp_port") or settings.yahoo_smtp_port),
        )
    raise ValueError("Unsupported email provider.")


def get_calendar_provider(provider: str, db: Session):
    provider = (provider or "").strip().lower()
    from app.services.integrations import connector
    plugin = connector.get("calendar", provider)
    if plugin is not None:
        return plugin.factory(db)
    if provider == "google":
        return GoogleCalendarProvider()
    if provider == "outlook":
        row = get_account(db, "calendar", "outlook")
        token = load_token(row)
        if not token:
            raise ValueError("Outlook Calendar is not connected.")
        return OutlookCalendarProvider(token, client_id=settings.microsoft_client_id, client_secret=settings.microsoft_client_secret, tenant=settings.microsoft_tenant, on_refresh=lambda new_token: save_token(db, kind="calendar", provider="outlook", token=new_token))
    if provider == "caldav":
        row = get_account(db, "calendar", "caldav")
        cfg = load_config(row)
        from app.services.integrations.caldav_provider import CalDAVProvider
        url = cfg.get("url") or settings.caldav_url
        username = cfg.get("username") or settings.caldav_username
        password = cfg.get("password") or settings.caldav_password
        if not (url and username and password):
            raise ValueError("CalDAV is not configured.")
        return CalDAVProvider(url=url, username=username, password=password)
    raise ValueError("Unsupported calendar provider.")
