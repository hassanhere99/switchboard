import asyncio
import json
import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.events import emit_event
from switchboard.models import Customer, Run, RunEvent


def parse(body: str) -> list[dict[str, Any]]:
    events = []
    for block in body.strip().split("\r\n\r\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "id" in fields:
            events.append({"id": int(fields["id"]), **json.loads(fields["data"])})
    return events


async def finished_run(client: AsyncClient, session: AsyncSession, seeded: None) -> uuid.UUID:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    body = {"customer_email": email, "subject": "s", "message": "m"}
    run_id = uuid.UUID((await client.post("/api/tickets", json=body)).json()["run"]["id"])
    for type_ in ("run.started", "tool.called", "tool.result", "run.completed"):
        await emit_event(run_id, type_, {"n": type_})
    await session.execute(update(Run).values(status="succeeded"))
    await session.commit()
    return run_id


async def test_events_stream_in_order_and_close_after_terminal_event(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    run_id = await finished_run(client, session, seeded)
    response = await client.get(f"/api/runs/{run_id}/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse(response.text)
    assert [e["type"] for e in events] == [
        "run.started",
        "tool.called",
        "tool.result",
        "run.completed",
    ]
    assert events[1]["payload"] == {"n": "tool.called"}
    assert [e["id"] for e in events] == sorted(e["id"] for e in events)


async def test_last_event_id_resumes_after_that_event(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    run_id = await finished_run(client, session, seeded)
    ids = (await session.scalars(select(RunEvent.id).order_by(RunEvent.id))).all()
    response = await client.get(
        f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(ids[1])}
    )
    assert [e["type"] for e in parse(response.text)] == ["tool.result", "run.completed"]


async def test_stream_closes_when_run_awaits_approval(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    run_id = await finished_run(client, session, seeded)
    await session.execute(update(Run).values(status="awaiting_approval"))
    await session.execute(RunEvent.__table__.delete().where(RunEvent.type == "run.completed"))
    await session.commit()
    response = await client.get(f"/api/runs/{run_id}/events")
    assert [e["type"] for e in parse(response.text)] == [
        "run.started",
        "tool.called",
        "tool.result",
    ]


async def test_events_for_unknown_run_is_404(client: AsyncClient) -> None:
    assert (await client.get(f"/api/runs/{uuid.uuid4()}/events")).status_code == 404


async def test_stream_waits_for_events_of_a_running_run(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    body = {"customer_email": email, "subject": "s", "message": "m"}
    run_id = uuid.UUID((await client.post("/api/tickets", json=body)).json()["run"]["id"])
    stream = asyncio.create_task(client.get(f"/api/runs/{run_id}/events"))
    await asyncio.sleep(0.7)
    assert not stream.done()
    await emit_event(run_id, "run.started")
    await emit_event(run_id, "run.completed", {"status": "succeeded"})
    response = await asyncio.wait_for(stream, timeout=5)
    assert [e["type"] for e in parse(response.text)] == ["run.started", "run.completed"]
