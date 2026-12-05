import asyncio

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.agents.graph import Graph
from switchboard.models import Customer, Run
from switchboard.worker.__main__ import worker_loop


async def test_worker_loop_processes_queued_runs_and_stops_on_signal(
    client: AsyncClient, session: AsyncSession, seeded: None, graph: Graph
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    for n in range(3):
        body = {"customer_email": email, "subject": f"s{n}", "message": "reset my password"}
        assert (await client.post("/api/tickets", json=body)).status_code == 201

    stop = asyncio.Event()
    workers = [asyncio.create_task(worker_loop(graph, f"w{n}", stop)) for n in range(2)]
    async with asyncio.timeout(20):
        while (await session.scalars(select(Run.status).where(Run.status != "succeeded"))).all():
            session.expire_all()
            await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(asyncio.gather(*workers), timeout=5)

    runs = (await session.scalars(select(Run))).all()
    assert [r.attempts for r in runs] == [1, 1, 1]
