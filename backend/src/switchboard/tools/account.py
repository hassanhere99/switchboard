import re
import uuid
from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState
from sqlalchemy import select, update

from switchboard.db import get_sessionmaker
from switchboard.models import Customer, Ticket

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
