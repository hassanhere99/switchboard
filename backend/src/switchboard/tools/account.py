import re
import uuid
from typing import Annotated, Any

from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.db import get_sessionmaker
from switchboard.models import Customer, CustomerMemory, Ticket
from switchboard.tools.idempotency import recorded_result, run_idempotent
from switchboard.tools.policy import await_approval

EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


@tool
async def get_customer_profile(
    customer_id: Annotated[uuid.UUID, InjectedState("customer_id")],
) -> str:
    """Look up the name, email and plan of the customer who opened this ticket."""
    async with get_sessionmaker()() as session:
        customer = await session.get_one(Customer, customer_id)
    return f"{customer.name} <{customer.email}>, {customer.plan} plan"


@tool
async def escalate_to_human(
    reason: str, ticket_id: Annotated[uuid.UUID, InjectedState("ticket_id")]
) -> str:
    """Hand the ticket to a human agent when the customer asks for one or you cannot help."""
    async with get_sessionmaker()() as session:
        await session.execute(
            update(Ticket).where(Ticket.id == ticket_id).values(status="escalated")
        )
        await session.commit()
    return "The ticket has been escalated to a human agent."


@tool
async def update_email(
    new_email: str, customer_id: Annotated[uuid.UUID, InjectedState("customer_id")]
) -> str:
    """Change the email address on the customer's account to new_email."""
    new_email = new_email.strip().lower()
    if not EMAIL_PATTERN.fullmatch(new_email):
        return f"'{new_email}' is not a valid email address."
    async with get_sessionmaker()() as session:
        taken = await session.scalar(
            select(Customer.id).where(Customer.email == new_email, Customer.id != customer_id)
        )
        if taken is not None:
            return "That email address is already used by another account."
        await session.execute(
            update(Customer).where(Customer.id == customer_id).values(email=new_email)
        )
        await session.commit()
    return f"The account email is now {new_email}."


@tool
async def delete_account(
    reason: str,
    run_id: Annotated[uuid.UUID, InjectedState("run_id")],
    ticket_id: Annotated[uuid.UUID, InjectedState("ticket_id")],
    customer_id: Annotated[uuid.UUID, InjectedState("customer_id")],
    tool_call_id: Annotated[str, InjectedToolCallId],
) -> str:
    """Delete the customer's account. A human operator always has to approve this first.

    Only call it when the customer clearly asks to delete their own account.
    """
    key = f"{run_id}:{tool_call_id}"
    if (done := await recorded_result(key)) is not None:
        return str(done["message"])
    async with get_sessionmaker()() as session:
        customer = await session.get_one(Customer, customer_id)
    if customer.deleted_at is not None:
        return "This account has already been deleted."

    args: dict[str, Any] = {"reason": reason, "customer_id": str(customer_id)}
    if rejection := await await_approval(run_id, ticket_id, tool_call_id, "delete_account", args):
        return rejection

    async def effect(session: AsyncSession) -> dict[str, Any]:
        """Soft delete: tickets, orders and refunds stay for audit.

        The profile is anonymised and the long-term memories, which are free-form personal data,
        are removed.
        """
        await session.execute(
            update(Customer)
            .where(Customer.id == customer_id, Customer.deleted_at.is_(None))
            .values(
                deleted_at=func.now(),
                email=f"deleted-{customer_id}@deleted.invalid",
                name="Deleted customer",
            )
        )
        await session.execute(
            delete(CustomerMemory).where(CustomerMemory.customer_id == customer_id)
        )
        return {"ok": True, "message": "The account has been deleted."}

    result = await run_idempotent(key, "delete_account", args, effect)
    return str(result["message"])
