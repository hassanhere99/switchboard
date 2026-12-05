import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from switchboard.agents.graph import Graph, build_graph
from switchboard.api.app import create_app
from switchboard.config import get_settings
from switchboard.db import get_engine, get_session, get_sessionmaker, psycopg_conninfo
from switchboard.models import Run
from switchboard.seed import seed
from switchboard.worker.queue import claim_run
from switchboard.worker.run import process_run

BACKEND_DIR = Path(__file__).parent.parent
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://switchboard:switchboard@localhost:5432/switchboard_test",
)


@pytest.fixture(scope="session", autouse=True)
def use_test_database() -> Iterator[None]:
    """Code that opens its own sessions (tools, events, worker) must hit the test database."""
    patch = pytest.MonkeyPatch()
    patch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    patch.setenv("ALLOW_NO_AUTH", "true")
    patch.delenv("API_KEYS", raising=False)
    caches = (get_settings, get_engine, get_sessionmaker)
    for cache in caches:
        cache.cache_clear()
    yield
    patch.undo()
    for cache in caches:
        cache.cache_clear()


@pytest.fixture(scope="session")
def seed_dir() -> Path:
    return BACKEND_DIR / "seed_data"


@pytest.fixture(scope="session")
def alembic_cfg() -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    return config


@pytest.fixture(scope="session")
async def engine(alembic_cfg: Config) -> AsyncIterator[AsyncEngine]:
    """Test database migrated to head once per session.

    Alembic's async env calls asyncio.run, so it has to run in a worker thread.
    """
    await asyncio.to_thread(command.downgrade, alembic_cfg, "base")
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")
    engine = create_async_engine(TEST_DATABASE_URL)
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_db(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        tables = (
            await conn.execute(
                text(
                    "SELECT string_agg(format('%I', tablename), ', ') FROM pg_tables "
                    "WHERE schemaname = 'public' "
                    "AND tablename NOT IN ('alembic_version', 'checkpoint_migrations')"
                )
            )
        ).scalar_one()
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session


@pytest.fixture
async def app(engine: AsyncEngine) -> AsyncIterator[FastAPI]:
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = override_session
    yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def seeded(session: AsyncSession, seed_dir: Path) -> None:
    await seed(session, seed_dir)


@pytest.fixture(scope="session")
async def graph(engine: AsyncEngine) -> AsyncIterator[Graph]:
    """Graph on a real AsyncPostgresSaver, set up exactly as the worker does."""
    pool = AsyncConnectionPool(
        psycopg_conninfo(TEST_DATABASE_URL),
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    await pool.open()
    checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
    await checkpointer.setup()
    yield build_graph(checkpointer)
    await pool.close()


@pytest.fixture
def work_once(graph: Graph) -> Callable[[], Awaitable[Run | None]]:
    """Claim and process one queued run, like a single iteration of the worker loop."""

    async def work() -> Run | None:
        async with get_sessionmaker()() as session:
            run = await claim_run(session, "test-worker")
        if run is not None:
            await process_run(graph, run, "test-worker")
        return run

    return work
