import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.api.deps import Session
from switchboard.api.schemas import (
    MessageCreate,
    MessageCreated,
    MessageOut,
    RunOut,
    TicketCreate,
    TicketCreated,
    TicketDetail,
    TicketOut,
)
from switchboard.models import Customer, Message, Run, Ticket

router = APIRouter(tags=["tickets"])


async def _enqueue_message(
    session: AsyncSession, ticket_id: uuid.UUID, content: str
) -> tuple[Message, Run]:
    """Add a customer message and the run that will answer it. The unique index on active runs
    makes a second concurrent run for the same ticket fail, which is reported as a conflict."""
    run = Run(ticket_id=ticket_id)
    session.add(run)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(409, "ticket already has an active run") from exc
    message = Message(ticket_id=ticket_id, role="customer", content=content, run_id=run.id)
    session.add(message)
    await session.flush()
    return message, run


@router.post("/tickets", status_code=201)
async def create_ticket(body: TicketCreate, session: Session) -> TicketCreated:
    customer = await session.scalar(select(Customer).where(Customer.email == body.customer_email))
    if customer is None:
        raise HTTPException(404, "customer not found")
    ticket = Ticket(customer_id=customer.id, subject=body.subject)
    session.add(ticket)
    await session.flush()
    _, run = await _enqueue_message(session, ticket.id, body.message)
    await session.commit()
    await session.refresh(ticket)
    return TicketCreated(ticket=TicketOut.model_validate(ticket), run=RunOut.model_validate(run))


@router.get("/tickets")
async def list_tickets(
    session: Session,
    status: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: datetime | None = None,
) -> list[TicketOut]:
    query = select(Ticket).order_by(Ticket.created_at.desc(), Ticket.id).limit(limit)
    if status is not None:
        query = query.where(Ticket.status == status)
    if before is not None:
        query = query.where(Ticket.created_at < before)
    return [TicketOut.model_validate(t) for t in await session.scalars(query)]


@router.get("/tickets/{ticket_id}")
async def get_ticket(ticket_id: uuid.UUID, session: Session) -> TicketDetail:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(404, "ticket not found")
    messages = await session.scalars(
        select(Message)
        .where(Message.ticket_id == ticket_id)
        .order_by(Message.created_at, Message.role)
    )
    latest_run = await session.scalar(
        select(Run).where(Run.ticket_id == ticket_id).order_by(Run.created_at.desc()).limit(1)
    )
    return TicketDetail(
        **TicketOut.model_validate(ticket).model_dump(),
        messages=[MessageOut.model_validate(m) for m in messages],
        latest_run=RunOut.model_validate(latest_run) if latest_run else None,
    )


@router.post("/tickets/{ticket_id}/messages", status_code=201)
async def add_message(
    ticket_id: uuid.UUID, body: MessageCreate, session: Session
) -> MessageCreated:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(404, "ticket not found")
    customer = await session.get_one(Customer, ticket.customer_id)
    if customer.deleted_at is not None:
        raise HTTPException(409, "account has been deleted")
    message, run = await _enqueue_message(session, ticket_id, body.content)
    ticket.status = "open"
    await session.commit()
    await session.refresh(ticket)
    return MessageCreated(
        message=MessageOut.model_validate(message), run=RunOut.model_validate(run)
    )
