"""Provider interfaces for email, calendar, and notifications.

The rest of the app should depend on these contracts, not concrete vendors.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass
class EmailMessageRef:
    provider: str
    external_id: str
    thread_id: str | None = None


@dataclass
class EmailMessage:
    provider: str
    external_id: str
    sender: str = ""
    subject: str = ""
    snippet: str = ""
    body_text: str = ""
    received_at: datetime | None = None
    is_unread: bool = False
    thread_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class CalendarEventRef:
    provider: str
    external_id: str
    calendar_id: str | None = None


@dataclass
class CalendarRemoteEvent:
    provider: str
    external_id: str
    title: str
    start_at: datetime
    end_at: datetime
    description: str | None = None
    location: str | None = None
    etag: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class EmailProvider(Protocol):
    provider: str

    def connect(self, **kwargs) -> dict: ...
    def disconnect(self) -> dict: ...
    def status(self) -> dict: ...
    def list_messages(self, query: str = "", limit: int = 20, unread_only: bool = False) -> list[EmailMessage]: ...
    def get_message(self, external_id: str) -> EmailMessage: ...
    def search_messages(self, query: str, limit: int = 20) -> list[EmailMessage]: ...
    def send_message(self, to: str, subject: str, body: str) -> dict: ...


class CalendarProvider(Protocol):
    provider: str

    def connect(self, **kwargs) -> dict: ...
    def disconnect(self) -> dict: ...
    def status(self) -> dict: ...
    def list_events(self, start: datetime, end: datetime) -> list[CalendarRemoteEvent]: ...
    def create_event(self, event: dict) -> CalendarRemoteEvent: ...
    def update_event(self, external_id: str, event: dict) -> CalendarRemoteEvent: ...
    def delete_event(self, external_id: str) -> None: ...


class NotificationSender(Protocol):
    channel: str

    def send(self, *, to: str, subject: str, body: str) -> dict: ...
