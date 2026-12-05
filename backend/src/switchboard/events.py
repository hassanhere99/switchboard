import uuid
from typing import Any

from switchboard.db import get_sessionmaker
from switchboard.models import RunEvent


async def emit_event(run_id: uuid.UUID, type: str, payload: dict[str, Any] | None = None) -> None:
    """Append an event in its own short transaction so it is visible to SSE readers immediately."""
    async with get_sessionmaker()() as session:
        session.add(RunEvent(run_id=run_id, type=type, payload=payload or {}))
        await session.commit()
