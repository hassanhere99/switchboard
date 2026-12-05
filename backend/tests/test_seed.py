from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.models import Customer, KbChunk, Order, Refund
from switchboard.seed import seed


async def counts(session: AsyncSession) -> list[int]:
    return [
        (await session.execute(select(func.count()).select_from(model))).scalar_one()
        for model in (Customer, Order, Refund, KbChunk)
    ]


async def test_seed_is_idempotent(session: AsyncSession, seed_dir: Path) -> None:
    await seed(session, seed_dir)
    first = await counts(session)
    await seed(session, seed_dir)
    assert await counts(session) == first
    customers, orders, refunds, chunks = first
    assert (customers, orders) == (6, 15)
    assert refunds >= 1
    assert chunks >= 8


async def test_seed_does_not_reset_existing_orders(session: AsyncSession, seed_dir: Path) -> None:
    await seed(session, seed_dir)
    order = (
        (await session.execute(select(Order).where(Order.refunded_cents == 0))).scalars().first()
    )
    assert order is not None
    order.refunded_cents = 100
    await session.commit()
    await seed(session, seed_dir)
    await session.refresh(order)
    assert order.refunded_cents == 100


async def test_seeded_orders_are_consistent_with_refunds(
    session: AsyncSession, seed_dir: Path
) -> None:
    await seed(session, seed_dir)
    orders = (await session.execute(select(Order))).scalars().all()
    refunded = dict(
        (
            await session.execute(
                select(Refund.order_id, func.sum(Refund.amount_cents)).group_by(Refund.order_id)
            )
        ).all()
    )
    assert all(o.refunded_cents == refunded.get(o.id, 0) for o in orders)
    assert {o.status for o in orders} == {"paid", "refunded", "partially_refunded"}
    assert any(o.amount_cents > 5000 for o in orders)
    assert any(o.amount_cents <= 5000 for o in orders)
