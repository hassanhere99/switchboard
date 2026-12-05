import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class CustomerOut(Out):
    id: uuid.UUID
    email: str
    name: str
    plan: str


class MessageOut(Out):
    id: uuid.UUID
    ticket_id: uuid.UUID
    role: str
    content: str
    run_id: uuid.UUID | None
    created_at: datetime


class RunOut(Out):
    id: uuid.UUID
    ticket_id: uuid.UUID
    status: str
    attempts: int
    error: str | None
    input_tokens: int
    output_tokens: int
    cost_usd: float
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class TicketOut(Out):
    id: uuid.UUID
    customer_id: uuid.UUID
    subject: str
    status: str
    created_at: datetime
    updated_at: datetime


class TicketDetail(TicketOut):
    messages: list[MessageOut]
    latest_run: RunOut | None


class TicketCreate(BaseModel):
    customer_email: str = Field(max_length=320)
    subject: str = Field(max_length=200)
    message: str = Field(max_length=5000)


class TicketCreated(BaseModel):
    ticket: TicketOut
    run: RunOut


class MessageCreate(BaseModel):
    content: str = Field(max_length=5000)


class MessageCreated(BaseModel):
    message: MessageOut
    run: RunOut


class ApprovalOut(Out):
    id: uuid.UUID
    run_id: uuid.UUID
    ticket_id: uuid.UUID
    action: str
    payload: dict[str, Any]
    status: str
    decision_reason: str | None
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime


class Decision(BaseModel):
    approved: bool
    reason: str = Field(default="", max_length=1000)
