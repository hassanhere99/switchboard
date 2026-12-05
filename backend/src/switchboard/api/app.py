from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.api.deps import authenticate, authenticate_stream
from switchboard.api.routes import approvals, customers, runs, tickets
from switchboard.config import get_settings
from switchboard.db import get_session
from switchboard.logging import configure_logging

router = APIRouter(prefix="/api")


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok"}


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if not settings.api_key_list and not settings.allow_no_auth:
        raise RuntimeError(
            "API_KEYS is empty; set it, or set ALLOW_NO_AUTH=true to run without auth"
        )
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = FastAPI(title="switchboard", lifespan=lifespan)
    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type", "X-Operator", "Last-Event-ID"],
        )
    app.include_router(router)
    protected = [Depends(authenticate)]
    for module in (approvals, customers, tickets):
        app.include_router(module.router, prefix="/api", dependencies=protected)
    app.include_router(runs.router, prefix="/api", dependencies=protected)
    app.include_router(
        runs.stream_router, prefix="/api", dependencies=[Depends(authenticate_stream)]
    )
    return app


app = create_app()
