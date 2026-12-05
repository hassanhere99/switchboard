import asyncio
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.models import Order, Refund, ToolExecution
from switchboard.tools.billing import issue_refund
from switchboard.tools.idempotency import recorded_result, run_idempotent

ORDER = uuid.UUID("0d000000-0000-4000-8000-000000000001")  # 49.00
MAYA = uuid.UUID("c1a00000-0000-4000-8000-000000000001")


async def refund(tool_call_id: str, amount_cents: int, run_id: uuid.UUID) -> str:
    call = {
        "name": "issue_refund",
        "id": tool_call_id,
        "type": "tool_call",
        "args": {
            "order_id": str(ORDER),
            "amount_cents": amount_cents,
            "reason": "test",
            "run_id": run_id,
            "ticket_id": uuid.uuid4(),
            "customer_id": MAYA,
        },
    }
    result = await issue_refund.ainvoke(call)
    return str(result.content)


async def test_effect_runs_once_and_later_calls_get_the_stored_result(
    session: AsyncSession,
) -> None:
    calls = 0

    async def effect(_: AsyncSession) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {"n": calls}

    first = await run_idempotent("k1", "t", {"a": 1}, effect)
    second = await run_idempotent("k1", "t", {"a": 1}, effect)

    assert (first, second, calls) == ({"n": 1}, {"n": 1}, 1)
    assert await recorded_result("k1") == {"n": 1}
    assert await recorded_result("other") is None


async def test_failed_effect_leaves_no_record_so_it_can_be_retried(session: AsyncSession) -> None:
    async def broken(_: AsyncSession) -> dict[str, Any]:
        raise RuntimeError("boom")

    try:
        await run_idempotent("k2", "t", {}, broken)
    except RuntimeError:
        pass
    assert await recorded_result("k2") is None

    async def works(_: AsyncSession) -> dict[str, Any]:
        return {"ok": True}

    assert await run_idempotent("k2", "t", {}, works) == {"ok": True}


async def test_concurrent_calls_with_one_key_perform_the_effect_once(session: AsyncSession) -> None:
    calls = 0

    async def slow_effect(_: AsyncSession) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.3)
        return {"n": calls}

    results = await asyncio.gather(*(run_idempotent("k3", "t", {}, slow_effect) for _ in range(4)))

    assert calls == 1
    assert results == [{"n": 1}] * 4
    assert len((await session.scalars(select(ToolExecution))).all()) == 1


async def test_concurrent_refunds_with_one_tool_call_id_make_one_refund(
    session: AsyncSession, seeded: None
) -> None:
    run_id = uuid.uuid4()
    messages = await asyncio.gather(*(refund("call-1", 1000, run_id) for _ in range(5)))

    assert len(set(messages)) == 1 and "Refunded 10.00" in messages[0]
    refunds = (await session.scalars(select(Refund).where(Refund.order_id == ORDER))).all()
    assert [r.amount_cents for r in refunds] == [1000]
    order = await session.get_one(Order, ORDER)
    assert order.refunded_cents == 1000


async def test_concurrent_refunds_of_one_order_never_exceed_the_amount(
    session: AsyncSession, seeded: None
) -> None:
    """Different tool calls pass validation together; the order row lock decides who gets it."""
    run_id = uuid.uuid4()
    messages = await asyncio.gather(*(refund(f"call-{n}", 3000, run_id) for n in range(4)))

    assert sum("Refunded 30.00" in m for m in messages) == 1
    assert sum("still refundable" in m for m in messages) == 3
    order = await session.get_one(Order, ORDER)
    assert (order.refunded_cents, order.status) == (3000, "partially_refunded")
    refunds = (await session.scalars(select(Refund).where(Refund.order_id == ORDER))).all()
    assert len(refunds) == 1
