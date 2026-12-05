import uuid
from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState
from sqlalchemy import select

from switchboard.db import get_sessionmaker
from switchboard.models import Order

MAX_ORDERS = 20


@tool
async def list_orders(
    customer_id: Annotated[uuid.UUID, InjectedState("customer_id")],
    order_id: str | None = None,
) -> str:
    """List the customer's orders, newest first, with amounts and refund status.

    Pass order_id to look up a single order.
    """
    query = select(Order).where(Order.customer_id == customer_id)
    if order_id is not None:
        try:
            query = query.where(Order.id == uuid.UUID(order_id))
        except ValueError:
            return f"'{order_id}' is not a valid order id."
    async with get_sessionmaker()() as session:
        orders = (
            await session.scalars(query.order_by(Order.created_at.desc()).limit(MAX_ORDERS))
        ).all()
    if not orders:
        return "No matching orders found for this customer."
    return "\n".join(
        f"order {o.id}: {o.amount_cents / 100:.2f} {o.currency}, status {o.status}, "
        f"refunded {o.refunded_cents / 100:.2f}, placed {o.created_at:%Y-%m-%d}"
        for o in orders
    )
