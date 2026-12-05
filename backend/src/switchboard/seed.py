import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.db import get_engine, get_sessionmaker
from switchboard.kb.ingest import ingest_document, load_documents
from switchboard.models import Customer, Order, Refund

SEED_DIR = Path("seed_data")


async def seed(session: AsyncSession, data_dir: Path = SEED_DIR) -> None:
    """Load demo data. Existing rows are left untouched, so re-running keeps later activity."""
    customers = json.loads((data_dir / "customers.json").read_text())
    await session.execute(insert(Customer).values(customers).on_conflict_do_nothing())
    customer_ids = dict((await session.execute(select(Customer.email, Customer.id))).all())

    now = datetime.now(UTC)
    orders = json.loads((data_dir / "orders.json").read_text())
    order_rows = []
    refund_rows = []
    for order in orders:
        refunds = order.get("refunds", [])
        refunded = sum(r["amount_cents"] for r in refunds)
        order_rows.append(
            {
                "id": uuid.UUID(order["id"]),
                "customer_id": customer_ids[order["customer"]],
                "amount_cents": order["amount_cents"],
                "refunded_cents": refunded,
                "status": (
                    "paid"
                    if refunded == 0
                    else "refunded"
                    if refunded == order["amount_cents"]
                    else "partially_refunded"
                ),
                "created_at": now - timedelta(days=order["days_ago"]),
            }
        )
        refund_rows += [
            {
                "order_id": uuid.UUID(order["id"]),
                "amount_cents": r["amount_cents"],
                "reason": r["reason"],
                "idempotency_key": f"seed:{order['id']}:{n}",
                "created_at": now - timedelta(days=order["days_ago"] - 1),
            }
            for n, r in enumerate(refunds)
        ]
    await session.execute(insert(Order).values(order_rows).on_conflict_do_nothing())
    await session.execute(insert(Refund).values(refund_rows).on_conflict_do_nothing())

    for slug, text in load_documents(data_dir / "kb").items():
        await ingest_document(session, slug, text)
    await session.commit()


async def main() -> None:
    async with get_sessionmaker()() as session:
        await seed(session)
    await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
