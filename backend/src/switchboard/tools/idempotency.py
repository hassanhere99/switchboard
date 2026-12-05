from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.db import get_sessionmaker
from switchboard.models import ToolExecution

Effect = Callable[[AsyncSession], Awaitable[dict[str, Any]]]


async def recorded_result(key: str) -> dict[str, Any] | None:
    """Result of an execution that already committed under `key`, if any."""
    async with get_sessionmaker()() as session:
        return await session.scalar(
            select(ToolExecution.result).where(ToolExecution.idempotency_key == key)
        )


async def run_idempotent(
    key: str, tool: str, args: dict[str, Any], effect: Effect
) -> dict[str, Any]:
    """Perform `effect` at most once per `key`; later calls return the stored result.

    The key is claimed first with INSERT ... ON CONFLICT DO NOTHING. A concurrent caller with the
    same key blocks on that insert until the first transaction ends: it then sees the committed
    row and returns its result, or, if the first one rolled back, claims the key itself.
    SELECT ... FOR UPDATE could not do this, because it locks nothing while the row does not exist.
    The effect runs in the same transaction as the claim, so both commit or neither does.
    """
    async with get_sessionmaker()() as session, session.begin():
        claimed = await session.scalar(
            insert(ToolExecution)
            .values(idempotency_key=key, tool=tool, args=args, result={})
            .on_conflict_do_nothing()
            .returning(ToolExecution.idempotency_key)
        )
        if claimed is None:
            stored = await session.execute(
                select(ToolExecution.result).where(ToolExecution.idempotency_key == key)
            )
            result: dict[str, Any] = stored.scalar_one()
            return result
        result = await effect(session)
        await session.execute(
            update(ToolExecution).where(ToolExecution.idempotency_key == key).values(result=result)
        )
        return result
