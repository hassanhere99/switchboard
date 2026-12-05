import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from langchain_core.tools import InjectedToolCallId, tool
from langgraph.prebuilt import InjectedState
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.db import get_sessionmaker
from switchboard.models import Order, Refund
from switchboard.tools.idempotency import recorded_result, run_idempotent
from switchboard.tools.policy import await_approval

MAX_ORDERS = 20
REFUND_WINDOW = timedelta(days=30)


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


def _refund_problem(order: Order | None, amount_cents: int) -> str | None:
    if order is None:
        return "No such order for this customer."
    if datetime.now(UTC) - order.created_at > REFUND_WINDOW:
        return (
            f"Order {order.id} was placed {order.created_at:%Y-%m-%d}, more than "
            f"{REFUND_WINDOW.days} days ago, so it is outside the refund window. Refunds are only "
            "possible within 30 days of the charge, except for charges made in error. A human "
            "agent can review it: offer to escalate."
        )
    refundable = order.amount_cents - order.refunded_cents
    if amount_cents > refundable:
        return (
            f"Cannot refund {amount_cents / 100:.2f}: only {refundable / 100:.2f} of this order "
            "is still refundable."
        )
    return None


@tool
async def issue_refund(
    order_id: str,
    amount_cents: int,
    reason: str,
    run_id: Annotated[uuid.UUID, InjectedState("run_id")],
    ticket_id: Annotated[uuid.UUID, InjectedState("ticket_id")],
    customer_id: Annotated[uuid.UUID, InjectedState("customer_id")],
    tool_call_id: Annotated[str, InjectedToolCallId],
) -> str:
    """Refund amount_cents (in cents) of one of the customer's orders.

    Large refunds wait for a human operator's approval; the result says whether it was approved.
    """
    key = f"{run_id}:{tool_call_id}"
    # Replays after the refund committed (a resumed run) must report it, not re-validate against
    # the order it already changed.
    if (done := await recorded_result(key)) is not None:
        return str(done["message"])
    if amount_cents <= 0:
        return "The refund amount must be positive."
    try:
        order_uuid = uuid.UUID(order_id)
    except ValueError:
        return f"'{order_id}' is not a valid order id."
    async with get_sessionmaker()() as session:
        order = await session.scalar(
            select(Order).where(Order.id == order_uuid, Order.customer_id == customer_id)
        )
    if problem := _refund_problem(order, amount_cents):
        return problem

    args: dict[str, Any] = {
        "order_id": str(order_uuid),
        "amount_cents": amount_cents,
        "reason": reason,
        "customer_id": str(customer_id),
    }
    if rejection := await await_approval(run_id, ticket_id, tool_call_id, "issue_refund", args):
        return rejection

    async def effect(session: AsyncSession) -> dict[str, Any]:
        # Locking the order serialises refunds of the same order, so the amount is checked again
        # against what is refundable now: it may have changed while the approval was pending.
        order = await session.scalar(
            select(Order)
            .where(Order.id == order_uuid, Order.customer_id == customer_id)
            .with_for_update()
        )
        if order is None or (problem := _refund_problem(order, amount_cents)):
            return {"ok": False, "message": problem or "No such order for this customer."}
        order.refunded_cents += amount_cents
        order.status = (
            "refunded" if order.refunded_cents == order.amount_cents else "partially_refunded"
        )
        session.add(
            Refund(order_id=order.id, amount_cents=amount_cents, reason=reason, idempotency_key=key)
        )
        return {
            "ok": True,
            "message": f"Refunded {amount_cents / 100:.2f} {order.currency} on order {order.id}.",
        }

    result = await run_idempotent(key, "issue_refund", args, effect)
    return str(result["message"])
