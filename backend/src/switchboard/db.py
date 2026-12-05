from collections.abc import AsyncIterator
from functools import lru_cache

from sqlalchemy import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from switchboard.config import get_settings


@lru_cache
def get_engine() -> AsyncEngine:
    return create_async_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


def psycopg_conninfo(database_url: str) -> str:
    """SQLAlchemy URL (`postgresql+psycopg://`) as the plain conninfo psycopg expects."""
    url = make_url(database_url).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)
