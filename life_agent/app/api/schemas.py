from datetime import datetime
from pydantic import BaseModel, Field, ConfigDict

class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: str | None = None
    priority: str = "medium"
    due_at: datetime | None = None

class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    description: str | None = None
    priority: str | None = None
    status: str | None = None
    due_at: datetime | None = None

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

class ReminderCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    remind_at: datetime
    recurrence: str | None = None

class PreferenceUpdate(BaseModel):
    value: str = Field(min_length=1, max_length=2000)

class DocumentAsk(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=20)

class GoogleCode(BaseModel):
    code: str = Field(min_length=1, max_length=2000)

class AppSettingsUpdate(BaseModel):
    llm_provider: str | None = None
    ollama_model: str | None = Field(default=None, max_length=200)
    ollama_base_url: str | None = Field(default=None, max_length=500)
    gemini_api_key: str | None = Field(default=None, max_length=500)
    gemini_model: str | None = Field(default=None, max_length=200)
    embedding_provider: str | None = None

class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)
