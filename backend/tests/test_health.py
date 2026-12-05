from collections.abc import AsyncIterator

from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from switchboard.db import get_session


async def test_healthz(client: AsyncClient) -> None:
    response = await client.get("/api/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz(client: AsyncClient) -> None:
    response = await client.get("/api/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_database_down(app: FastAPI, client: AsyncClient) -> None:
    engine = create_async_engine(
        "postgresql+psycopg://switchboard:switchboard@localhost:1/none",
        connect_args={"connect_timeout": 1},
    )

    async def broken_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            yield session

    app.dependency_overrides[get_session] = broken_session
    response = await client.get("/api/readyz")
    await engine.dispose()
    assert response.status_code == 503
