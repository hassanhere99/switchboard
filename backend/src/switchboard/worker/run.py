import asyncio
import time
import uuid
from typing import Any, Literal

import structlog
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, Interrupt, StateSnapshot
from sqlalchemy import select

from switchboard.agents.graph import Graph
from switchboard.agents.llm import run_usage
from switchboard.config import get_settings
from switchboard.db import get_sessionmaker
from switchboard.events import emit_event
from switchboard.models import Approval, Message, Run, Ticket
from switchboard.worker.queue import finish_run, pause_run

log = structlog.get_logger()


async def build_input(run: Run) -> dict[str, Any]:
    """Graph input for a run: the customer messages that triggered it.

    Message ids double as LangGraph message ids, so they never duplicate in the checkpointed
    conversation. `route` and `hops` are reset because they are per-run state.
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


def pending_interrupts(snapshot: StateSnapshot) -> list[Interrupt]:
    return [i for task in snapshot.tasks for i in task.interrupts]


async def build_resume(interrupts: list[Interrupt]) -> Command[Any] | None:
    """Resume command carrying the operators' decisions; None while any of them is still open.

    The graph resumes once for all the approvals it is waiting on, so a pause that several
    interrupts share is never resumed half-decided.
    """
    approval_ids = [uuid.UUID(i.value["approval_id"]) for i in interrupts]
    async with get_sessionmaker()() as session:
        approvals = {
            a.id: a
            for a in await session.scalars(select(Approval).where(Approval.id.in_(approval_ids)))
        }
    if any(a.status == "pending" for a in approvals.values()):
        return None
    decisions = {
        i.id: {
            "approved": approvals[uuid.UUID(i.value["approval_id"])].status == "approved",
            "reason": approvals[uuid.UUID(i.value["approval_id"])].decision_reason or "",
        }
        for i in interrupts
    }
    return Command(resume=next(iter(decisions.values())) if len(decisions) == 1 else decisions)


async def process_run(graph: Graph, run: Run, worker_id: str) -> None:
    """Execute one claimed run and record how it ended: finished, failed or parked on approvals.

    Every log line written meanwhile, tools included, carries the run's ids.
    """
    with structlog.contextvars.bound_contextvars(
        run_id=str(run.id), ticket_id=str(run.ticket_id), attempt=run.attempts
    ):
        await _process_run(graph, run, worker_id)


async def _process_run(graph: Graph, run: Run, worker_id: str) -> None:
    started = time.monotonic()
    usage = UsageMetadataCallbackHandler()
    config: RunnableConfig = {
        "configurable": {"thread_id": str(run.ticket_id)},
        "callbacks": [usage],
    }
    error: str | None = None
    waiting = False
    try:
        snapshot = await graph.aget_state(config)
        started_before = str(snapshot.values.get("run_id")) == str(run.id)
        interrupts = pending_interrupts(snapshot) if started_before else []
        graph_input: Any = None
        invoke = True
        if interrupts:
            # Paused on approvals. Never `ainvoke(None)` here: that would re-run the interrupted
            # node without the decisions.
            graph_input = await build_resume(interrupts)
            invoke = graph_input is not None
            if invoke:
                await emit_event(run.id, "run.resumed", {"attempt": run.attempts})
        else:
            await emit_event(run.id, "run.started", {"attempt": run.attempts})
            # A reclaimed run finds its own checkpoint: continue it rather than feed the input in
            # again, which would restart the graph and repeat steps that already ran.
            if not started_before:
                graph_input = await build_input(run)
            else:
                invoke = bool(snapshot.next)
        if invoke:
            await asyncio.wait_for(graph.ainvoke(graph_input, config), get_settings().run_timeout_s)
            waiting = bool(pending_interrupts(await graph.aget_state(config)))
        else:
            waiting = bool(interrupts)
    except Exception as exc:
        log.exception("run failed")
        error = str(exc) or type(exc).__name__
    if waiting and not error:
        async with get_sessionmaker()() as session:
            parked = await pause_run(session, run, worker_id, run_usage(usage.usage_metadata))
        log.info("run paused", status=parked)
        return
    status: Literal["succeeded", "failed"] = "failed" if error else "succeeded"
    if error:
        await emit_event(run.id, "run.failed", {"error": error})
    else:
        await emit_event(run.id, "run.completed", {"status": status})
    async with get_sessionmaker()() as session:
        owned = await finish_run(
            session, run, worker_id, status, run_usage(usage.usage_metadata), error
        )
        # Tokens and cost are the run's totals over every pass; duration_ms is this pass only,
        # because time spent waiting for an operator is not processing time.
        totals = await session.get_one(Run, run.id, populate_existing=True)
    log.info(
        "run finished",
        status=status,
        owned=owned,
        duration_ms=round((time.monotonic() - started) * 1000),
        input_tokens=totals.input_tokens,
        output_tokens=totals.output_tokens,
        cost_usd=float(totals.cost_usd),
    )
