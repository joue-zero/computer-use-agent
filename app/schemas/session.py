from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class SessionStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    FAILED = "failed"


class SessionResponse(BaseModel):
    id: str
    status: SessionStatus
    model: str
    provider: str
    created_at: datetime
    updated_at: datetime


class MessageCreateRequest(BaseModel):
    content: str = Field(min_length=1)


class MessageResponse(BaseModel):
    id: int
    session_id: str
    role: str
    content: str
    created_at: datetime


class SessionEvent(BaseModel):
    id: int
    session_id: str
    event_type: str
    payload: str
    created_at: datetime

