import asyncio
import contextlib
import os
import signal
import socket

import structlog
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from switchboard.agents.graph import Graph, build_graph
from switchboard.config import get_settings
from switchboard.db import get_engine, get_sessionmaker, psycopg_conninfo
from switchboard.logging import configure_logging
from switchboard.worker.queue import claim_run, reap_stale_runs
from switchboard.worker.run import process_run

log = structlog.get_logger()
REAP_INTERVAL_S = 30


async def _sleep_unless_stopped(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), seconds)


async def worker_loop(graph: Graph, worker_id: str, stop: asyncio.Event) -> None:
    poll_interval = get_settings().worker_poll_interval
    while not stop.is_set():
        try:
            async with get_sessionmaker()() as session:
                run = await claim_run(session, worker_id)
            if run is None:
                await _sleep_unless_stopped(stop, poll_interval)
            else:
                await process_run(graph, run, worker_id)
        except Exception:
            log.exception("worker loop error", worker_id=worker_id)
            await _sleep_unless_stopped(stop, poll_interval)


async def reaper_loop(stop: asyncio.Event) -> None:
    settings = get_settings()
    while not stop.is_set():
        try:
            async with get_sessionmaker()() as session:
                count = await reap_stale_runs(
                    session, settings.run_timeout_s, settings.reap_grace_s, settings.max_attempts
                )
            if count:
                log.warning("reaped stale runs", count=count)
        except Exception:
            log.exception("reaper error")
        await _sleep_unless_stopped(stop, REAP_INTERVAL_S)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    pool = AsyncConnectionPool(
        psycopg_conninfo(settings.database_url),
        min_size=1,
        max_size=settings.worker_concurrency + 2,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    await pool.open()
    try:
        checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
        await checkpointer.setup()
        graph = build_graph(checkpointer)
        prefix = f"{socket.gethostname()}:{os.getpid()}"
        tasks = [
            asyncio.create_task(worker_loop(graph, f"{prefix}:{n}", stop))
            for n in range(settings.worker_concurrency)
        ]
        tasks.append(asyncio.create_task(reaper_loop(stop)))
        log.info("worker started", concurrency=settings.worker_concurrency)
        await stop.wait()
        log.info("shutting down", grace_s=settings.shutdown_grace_s)
        _, pending = await asyncio.wait(tasks, timeout=settings.shutdown_grace_s)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        if pending:
            log.warning(
                "cancelled in-flight runs; the reaper will requeue them", count=len(pending)
            )
    finally:
        await pool.close()
        await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
