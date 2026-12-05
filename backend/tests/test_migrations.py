import asyncio

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from switchboard.models import Base


async def table_names(engine: AsyncEngine) -> set[str]:
    """Tables Alembic manages; the LangGraph checkpointer creates its own `checkpoint*` tables."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname='public' AND tablename NOT LIKE 'checkpoint%'"
            )
        )
        return {row[0] for row in rows}


async def test_downgrade_upgrade_roundtrip(engine: AsyncEngine, alembic_cfg: Config) -> None:
    await asyncio.to_thread(command.downgrade, alembic_cfg, "base")
    assert await table_names(engine) == {"alembic_version"}
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    assert set(Base.metadata.tables) <= await table_names(engine)


async def test_models_match_migration(engine: AsyncEngine) -> None:
    def diff(sync_conn) -> list:  # type: ignore[no-untyped-def]
        context = MigrationContext.configure(
            sync_conn,
            opts={
                "compare_type": True,
                "include_object": lambda obj, name, type_, reflected, compare_to: (
                    not (type_ == "table" and (name or "").startswith("checkpoint"))
                ),
            },
        )
        return compare_metadata(context, Base.metadata)

    async with engine.connect() as conn:
        assert await conn.run_sync(diff) == []


async def test_one_active_run_per_ticket(session: AsyncSession) -> None:
    await session.execute(
        text(
            "INSERT INTO customers (id, email, name, plan) "
            "VALUES (gen_random_uuid(), 'a@example.com', 'A', 'free')"
        )
    )
    await session.execute(
        text("INSERT INTO tickets (customer_id, subject) SELECT id, 's' FROM customers")
    )
    insert_run = text("INSERT INTO runs (ticket_id, status) SELECT id, :status FROM tickets")
    await session.execute(insert_run, {"status": "succeeded"})
    await session.execute(insert_run, {"status": "succeeded"})
    await session.execute(insert_run, {"status": "queued"})
    with pytest.raises(IntegrityError):
        await session.execute(insert_run, {"status": "running"})


async def test_status_check_constraint(session: AsyncSession) -> None:
    with pytest.raises(IntegrityError):
        await session.execute(
            text(
                "INSERT INTO customers (email, name, plan) "
                "VALUES ('a@example.com', 'A', 'platinum')"
            )
        )
