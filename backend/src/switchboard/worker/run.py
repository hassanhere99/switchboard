import asyncio
from typing import Any, Literal

import structlog
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from sqlalchemy import select

from switchboard.agents.graph import Graph
from switchboard.agents.llm import run_usage
from switchboard.config import get_settings
from switchboard.db import get_sessionmaker
from switchboard.events import emit_event
from switchboard.models import Message, Run, Ticket
from switchboard.worker.queue import finish_run

log = structlog.get_logger()


async def build_input(run: Run) -> dict[str, Any]:
    """Graph input for a run: the customer messages that triggered it.

    Message ids double as LangGraph message ids, so they never duplicate in the checkpointed
    conversation. `route` and `hops` are reset because they are per-run state.
    Resuming after an approval decision (Phase 5) returns `Command(resume=...)` from here instead.
    """
    async with get_sessionmaker()() as session:
        ticket = await session.get_one(Ticket, run.ticket_id)
        messages = (
            await session.scalars(
                select(Message)
                .where(Message.run_id == run.id, Message.role == "customer")
                .order_by(Message.created_at)
            )
        ).all()
    return {
        "messages": [HumanMessage(m.content, id=str(m.id)) for m in messages],
        "ticket_id": run.ticket_id,
        "customer_id": ticket.customer_id,
        "run_id": run.id,
        "route": None,
        "hops": 0,
    }


async def process_run(graph: Graph, run: Run, worker_id: str) -> None:
    """Execute one claimed run and record how it ended."""
    run_log = log.bind(run_id=str(run.id), ticket_id=str(run.ticket_id))
    usage = UsageMetadataCallbackHandler()
    config: RunnableConfig = {
        "configurable": {"thread_id": str(run.ticket_id)},
        "callbacks": [usage],
    }
    await emit_event(run.id, "run.started", {"attempt": run.attempts})
    error: str | None = None
    try:
        # A reclaimed run finds its own checkpoint: continue it rather than feed the input in
        # again, which would restart the graph and repeat steps that already ran.
        snapshot = await graph.aget_state(config)
        started_before = str(snapshot.values.get("run_id")) == str(run.id)
        if not started_before or snapshot.next:
            graph_input: Any = None if started_before else await build_input(run)
            await asyncio.wait_for(graph.ainvoke(graph_input, config), get_settings().run_timeout_s)
    except Exception as exc:
        run_log.exception("run failed")
        error = str(exc) or type(exc).__name__
    status: Literal["succeeded", "failed"] = "failed" if error else "succeeded"
    if error:
        await emit_event(run.id, "run.failed", {"error": error})
    else:
        await emit_event(run.id, "run.completed", {"status": status})
    async with get_sessionmaker()() as session:
        owned = await finish_run(
            session, run, worker_id, status, run_usage(usage.usage_metadata), error
        )
    run_log.info("run finished", status=status, owned=owned)
