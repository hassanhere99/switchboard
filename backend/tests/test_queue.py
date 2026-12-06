import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from switchboard.models import Customer, Run, RunEvent, Ticket
from switchboard.worker.queue import claim_run, finish_run, reap_stale_runs


async def make_run(session: AsyncSession, status: str = "queued") -> Run:
    customer = Customer(email=f"{uuid.uuid4()}@example.com", name="Test", plan="free")
    session.add(customer)
    await session.flush()
    ticket = Ticket(customer_id=customer.id, subject="subject")
    session.add(ticket)
    await session.flush()
    run = Run(ticket_id=ticket.id, status=status)
    session.add(run)
    await session.commit()
    return run


async def test_concurrent_claims_take_each_run_exactly_once(engine: AsyncEngine) -> None:
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker() as session:
        queued = {(await make_run(session)).id for _ in range(12)}

    async def claimer(name: str) -> list[uuid.UUID]:
        claimed = []
        while True:
            async with sessionmaker() as session:
                run = await claim_run(session, name)
            if run is None:
                return claimed
            claimed.append(run.id)

    results = await asyncio.gather(*(claimer(f"worker-{n}") for n in range(8)))
    claimed = [run_id for result in results for run_id in result]
    assert sorted(claimed) == sorted(queued)
    async with sessionmaker() as session:
        runs = (await session.scalars(select(Run))).all()
    assert {r.attempts for r in runs} == {1}
    assert {r.status for r in runs} == {"running"}


async def test_claim_takes_oldest_first_and_returns_none_when_empty(session: AsyncSession) -> None:
    first = await make_run(session)
    second = await make_run(session)
    assert (await claim_run(session, "w")).id == first.id  # type: ignore[union-attr]
    assert (await claim_run(session, "w")).id == second.id  # type: ignore[union-attr]
    assert await claim_run(session, "w") is None


async def test_reaper_requeues_stale_runs_and_fails_exhausted_ones(session: AsyncSession) -> None:
    stale_at = datetime.now(UTC) - timedelta(seconds=600)
    retry, exhausted, fresh = [await make_run(session, "running") for _ in range(3)]
    for run, attempts, locked_at in (
        (retry, 1, stale_at),
        (exhausted, 3, stale_at),
        (fresh, 1, datetime.now(UTC)),
    ):
        await session.execute(
            update(Run)
            .where(Run.id == run.id)
            .values(attempts=attempts, locked_at=locked_at, locked_by="dead")
        )
    await session.commit()

    assert await reap_stale_runs(session, 300, 60, max_attempts=3) == 2

    statuses = dict((await session.execute(select(Run.id, Run.status))).all())
    assert statuses == {retry.id: "queued", exhausted.id: "failed", fresh.id: "running"}
    assert (await session.get_one(Run, retry.id)).locked_by is None
    assert (await session.get_one(Ticket, exhausted.ticket_id)).status == "failed"
    events = (await session.scalars(select(RunEvent))).all()
    assert [(e.run_id, e.type) for e in events] == [(exhausted.id, "run.failed")]


async def test_reaper_leaves_runs_alone_until_timeout_plus_grace(session: AsyncSession) -> None:
    within_timeout, within_grace, beyond_grace = [
        await make_run(session, "running") for _ in range(3)
    ]
    for run, age_s in ((within_timeout, 301), (within_grace, 359), (beyond_grace, 361)):
        await session.execute(
            update(Run)
            .where(Run.id == run.id)
            .values(
                attempts=1, locked_at=datetime.now(UTC) - timedelta(seconds=age_s), locked_by="w"
            )
        )
    await session.commit()

    assert await reap_stale_runs(session, 300, 60, max_attempts=3) == 1

    statuses = dict((await session.execute(select(Run.id, Run.status))).all())
    assert statuses == {
        within_timeout.id: "running",
        within_grace.id: "running",
        beyond_grace.id: "queued",
    }


async def test_finish_run_is_fenced_by_owner_and_accumulates_usage(session: AsyncSession) -> None:
    run = await make_run(session)
    claimed = await claim_run(session, "me")
    assert claimed is not None
    usage = (10, 5, Decimal("0.000123"))

    assert not await finish_run(session, claimed, "someone-else", "succeeded", usage)
    assert await finish_run(session, claimed, "me", "succeeded", usage)
    assert not await finish_run(session, claimed, "me", "succeeded", usage)

    await session.refresh(run)
    assert (run.status, run.input_tokens, run.output_tokens) == ("succeeded", 10, 5)
    assert run.cost_usd == Decimal("0.000123")
    assert (await session.get_one(Ticket, run.ticket_id)).status == "resolved"
