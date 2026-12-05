import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException
from sqlalchemy import select
from sse_starlette import EventSourceResponse

from switchboard.api.deps import Session
from switchboard.api.schemas import RunOut
from switchboard.db import get_sessionmaker
from switchboard.models import Run, RunEvent

router = APIRouter(tags=["runs"])
# Separate router so the app can authenticate it with the variant that accepts `?token=`.
stream_router = APIRouter(tags=["runs"])

POLL_INTERVAL_S = 0.5
TERMINAL_EVENTS = {"run.completed", "run.failed"}
IN_PROGRESS = {"queued", "running"}


async def _poll(run_id: uuid.UUID, after: int) -> tuple[str, list[RunEvent]]:
    """Run status and the events after `after`, each poll in its own short session.

    Status is read first: once it is no longer in progress, every event the run will ever emit has
    already been committed, so the events read next are complete.
    """
    async with get_sessionmaker()() as session:
        status = await session.scalar(select(Run.status).where(Run.id == run_id))
        events = await session.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.id > after)
            .order_by(RunEvent.id)
            .limit(100)
        )
        return status or "failed", list(events)


async def _stream(run_id: uuid.UUID, last_id: int) -> AsyncIterator[dict[str, Any]]:
    while True:
        status, events = await _poll(run_id, last_id)
        for event in events:
            last_id = event.id
            yield {
                "id": str(event.id),
                "data": json.dumps(
                    {
                        "type": event.type,
                        "payload": event.payload,
                        "created_at": event.created_at.isoformat(),
                    }
                ),
            }
            if event.type in TERMINAL_EVENTS:
                return
        if not events and status not in IN_PROGRESS:
            return
        await asyncio.sleep(POLL_INTERVAL_S)


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, session: Session) -> RunOut:
    run = await session.get(Run, run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return RunOut.model_validate(run)


@stream_router.get("/runs/{run_id}/events")
async def run_events(
    run_id: uuid.UUID,
    session: Session,
    last_event_id: Annotated[int, Header()] = 0,
) -> EventSourceResponse:
    if await session.get(Run, run_id) is None:
        raise HTTPException(404, "run not found")
    await session.close()
    return EventSourceResponse(_stream(run_id, last_event_id))
