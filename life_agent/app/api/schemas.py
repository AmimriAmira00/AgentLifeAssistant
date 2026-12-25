from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: str | None = None
    priority: str = "medium"
    due_at: datetime | None = None
    start_at: datetime | None = None
    estimated_minutes: int | None = Field(default=None, gt=0, le=1440)
    actual_minutes: int | None = Field(default=None, ge=0, le=1440)
    category: str | None = Field(default=None, max_length=80)
    progress: int = Field(default=0, ge=0, le=100)
    recurrence: str | None = Field(default=None, max_length=120)
    depends_on_task_id: int | None = None
    energy_level: str = "medium"
    status: str = "pending"
    parent_id: int | None = None


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    description: str | None = None
    priority: str | None = None
    status: str | None = None
    due_at: datetime | None = None
    start_at: datetime | None = None
    estimated_minutes: int | None = Field(default=None, gt=0, le=1440)
    actual_minutes: int | None = Field(default=None, ge=0, le=1440)
    category: str | None = Field(default=None, max_length=80)
    progress: int | None = Field(default=None, ge=0, le=100)
    recurrence: str | None = Field(default=None, max_length=120)
    depends_on_task_id: int | None = None
    energy_level: str | None = None


class EventCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    start_at: datetime
    end_at: datetime
    description: str | None = None
    location: str | None = None
    is_flexible: bool = True


class EventUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    start_at: datetime | None = None
    end_at: datetime | None = None
    description: str | None = None
    location: str | None = None
    is_flexible: bool | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: int | None = None


class ConfirmRequest(BaseModel):
    approved: bool


class PlanApproval(BaseModel):
    day: str | None = None


class PlanApplyChanges(BaseModel):
    day: str | None = None
    accepted_edit_ids: list[int] = Field(default_factory=list)
    include_focus_blocks: bool = True


class PreferenceUpdate(BaseModel):
    value: str = Field(min_length=1, max_length=500)


class ReminderCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    remind_at: datetime
    recurrence: str | None = Field(default=None, max_length=120)


class DocumentAsk(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=4, ge=1, le=10)


class GoogleCode(BaseModel):
    code: str = Field(min_length=1)
    state: str | None = None


class AppSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    llm_provider: str | None = None
    ollama_model: str | None = None
    ollama_base_url: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    embedding_provider: str | None = None


class OAuthCode(BaseModel):
    code: str = Field(min_length=1)
    state: str | None = None


class YahooConnectRequest(BaseModel):
    email: str = Field(min_length=3, max_length=240)
    app_password: str = Field(min_length=1, max_length=500)
    imap_host: str = "imap.mail.yahoo.com"
    imap_port: int = Field(default=993, ge=1, le=65535)
    smtp_host: str = "smtp.mail.yahoo.com"
    smtp_port: int = Field(default=587, ge=1, le=65535)


class CalDAVConnectRequest(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    username: str = Field(min_length=1, max_length=240)
    password: str = Field(min_length=1, max_length=500)


class IntegrationDisconnectRequest(BaseModel):
    confirm: bool = True


class EmailSendRequest(BaseModel):
    to: str = Field(min_length=3, max_length=320)
    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1, max_length=20000)
    confirm_send: bool = False


class EmailAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    query: str = ""
    unread_only: bool = False
    limit: int = Field(default=20, ge=1, le=25)


class CalendarConnectOutlook(BaseModel):
    code: str = Field(min_length=1)
    state: str | None = None


class CalendarConnectCalDAV(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    username: str = Field(min_length=1, max_length=240)
    password: str = Field(min_length=1, max_length=500)


class ExternalEventCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    start_at: datetime
    end_at: datetime
    description: str | None = None
    location: str | None = None


class ExternalEventUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    start_at: datetime
    end_at: datetime
    description: str | None = None
    location: str | None = None


class NotificationPreferenceUpdate(BaseModel):
    value: str = Field(min_length=1, max_length=500)


class TaskPostpone(BaseModel):
    new_due_at: datetime | None = None
    new_start_at: datetime | None = None
    reason: str | None = Field(default=None, max_length=500)


class WorkPreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_start: str | None = None
    work_end: str | None = None
    study_start: str | None = None
    study_end: str | None = None
    workdays: str | None = None
    max_continuous_minutes: int | None = None
    break_frequency_minutes: int | None = None
    break_duration_minutes: int | None = None
    demanding_tasks_per_day: int | None = None
    preferred_activity_days: dict[str, str] | str | None = None
    productivity_peak: str | None = None


class TimeBlockRequest(BaseModel):
    start_day: str | None = None
    days: int = Field(default=1, ge=1, le=7)
    task_ids: list[int] | None = None
    project_id: int | None = None
    include_habits: bool = True


class ReplanRequest(BaseModel):
    day: str | None = None
    horizon_days: int = Field(default=1, ge=1, le=7)
    trigger: dict | None = None
    auto_detect: bool = True
    affected_task_ids: list[int] | None = None
    affected_event_ids: list[int] | None = None


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    due_at: datetime | None = None
    status: str = "active"


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = None
    due_at: datetime | None = None
    status: str | None = None


class MilestoneCreate(BaseModel):
    project_id: int
    title: str = Field(min_length=1, max_length=240)
    due_at: datetime | None = None
    status: str = "pending"


class MilestoneUpdate(BaseModel):
    completed: bool = True


class HabitCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    schedule_type: str = "daily"
    schedule_days: str | None = None
    time_of_day: str | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=480)
    category: str | None = Field(default=None, max_length=80)
    is_active: bool = True
    show_on_calendar: bool = False
    reminder_enabled: bool = False


class HabitUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    description: str | None = None
    schedule_type: str | None = None
    schedule_days: str | None = None
    time_of_day: str | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=480)
    category: str | None = Field(default=None, max_length=80)
    is_active: bool | None = None
    show_on_calendar: bool | None = None
    reminder_enabled: bool | None = None


class HabitCompleteRequest(BaseModel):
    on_date: str | None = None
    note: str | None = Field(default=None, max_length=500)


# Phase 4: memory, auth, proactive assistance, privacy and backup controls.
class MemoryCreate(BaseModel):
    category: str = "fact"
    key: str | None = Field(default=None, max_length=120)
    content: str = Field(min_length=1, max_length=2000)
    source: str = "user"
    confidence: str = "confirmed"
    valid_until: datetime | None = None
    replace: bool = True


class MemoryUpdate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    confidence: str = "confirmed"


class AuthSetup(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=10, max_length=256)
    enable_auth: bool = True


class AuthLogin(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class AuthToggle(BaseModel):
    enabled: bool


class ProactiveConfig(BaseModel):
    enabled: bool | None = None
    mode: str | None = None


class InsightStatus(BaseModel):
    status: str


class BackupNote(BaseModel):
    note: str | None = Field(default=None, max_length=240)


class RestoreRequest(BaseModel):
    filename: str = Field(min_length=3, max_length=200)


class ExportRequest(BaseModel):
    include_conversations: bool = True


class DataDeletionRequest(BaseModel):
    confirmation: str = Field(min_length=1, max_length=100)
