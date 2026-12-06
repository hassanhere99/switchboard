import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Literal

from sqlalchemy import case, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.models import Approval, Run, RunEvent, Ticket

CLAIM_SQL = text(
    """
    UPDATE runs SET status = 'running', locked_by = :worker, locked_at = now(),
           attempts = attempts + 1, started_at = coalesce(started_at, now())
    WHERE id = (SELECT id FROM runs WHERE status = 'queued'
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
    RETURNING *
    """
)


async def claim_run(session: AsyncSession, worker_id: str) -> Run | None:
    result = await session.execute(select(Run).from_statement(CLAIM_SQL), {"worker": worker_id})
    run = result.scalar_one_or_none()
    await session.commit()
    return run


async def finish_run(
    session: AsyncSession,
    run: Run,
    worker_id: str,
    status: Literal["succeeded", "failed"],
    usage: tuple[int, int, Decimal],
    error: str | None = None,
) -> bool:
    """Close a run this worker still owns; returns False if the reaper took it away meanwhile."""
    input_tokens, output_tokens, cost = usage
    closed = await session.execute(
        update(Run)
        .where(Run.id == run.id, Run.status == "running", Run.locked_by == worker_id)
        .values(
            status=status,
            error=error,
            finished_at=func.now(),
            input_tokens=Run.input_tokens + input_tokens,
            output_tokens=Run.output_tokens + output_tokens,
            cost_usd=Run.cost_usd + cost,
        )
        .returning(Run.id)
    )
    owned = closed.first() is not None
    if owned:
        # An escalation tool call sets the ticket to 'escalated' during the run; keep it.
        ticket_status = (
            case((Ticket.status == "escalated", "escalated"), else_="resolved")
            if status == "succeeded"
            else "failed"
        )
        await session.execute(
            update(Ticket).where(Ticket.id == run.ticket_id).values(status=ticket_status)
        )
        if status == "failed":
            await reject_pending_approvals(session, [run.id])
    await session.commit()
    return owned


async def reject_pending_approvals(session: AsyncSession, run_ids: list[uuid.UUID]) -> None:
    """A failed run never resumes, so approvals still open on it can no longer be acted on."""
    await session.execute(
        update(Approval)
        .where(Approval.run_id.in_(run_ids), Approval.status == "pending")
        .values(
            status="rejected",
            decision_reason="Run failed",
            decided_by="system",
            decided_at=func.now(),
        )
    )


async def pause_run(
    session: AsyncSession, run: Run, worker_id: str, usage: tuple[int, int, Decimal]
) -> Literal["awaiting_approval", "queued"] | None:
    """Park a run whose graph is waiting for approvals; None if the reaper took it away meanwhile.

    An operator can decide while the run is still `running`, in which case the decision endpoint
    leaves the run alone. The run row lock taken here orders this against that endpoint, so
    whichever of the two comes second sees the other's work: if nothing is pending any more, the
    run goes straight back to the queue.
    """
    input_tokens, output_tokens, cost = usage
    locked = await session.scalar(
        select(Run.id)
        .where(Run.id == run.id, Run.status == "running", Run.locked_by == worker_id)
        .with_for_update()
    )
    if locked is None:
        await session.rollback()
        return None
    pending = await session.scalar(
        select(func.count())
        .select_from(Approval)
        .where(Approval.run_id == run.id, Approval.status == "pending")
    )
    status: Literal["awaiting_approval", "queued"] = "awaiting_approval" if pending else "queued"
    await session.execute(
        update(Run)
        .where(Run.id == run.id)
        .values(
            status=status,
            locked_by=None,
            locked_at=None,
            attempts=0,
            input_tokens=Run.input_tokens + input_tokens,
            output_tokens=Run.output_tokens + output_tokens,
            cost_usd=Run.cost_usd + cost,
        )
    )
    await session.execute(
        update(Ticket)
        .where(Ticket.id == run.ticket_id)
        .values(status="awaiting_approval" if pending else "open")
    )
    await session.commit()
    return status


async def reap_stale_runs(
    session: AsyncSession, run_timeout_s: int, reap_grace_s: int, max_attempts: int
) -> int:
    """Requeue runs locked for longer than any live worker can hold them, or fail them after too
    many attempts.

    `locked_at` is never refreshed after the claim, so a live run is only safe from the reaper
    while it finishes within `run_timeout_s + reap_grace_s` of the claim. The graph is capped at
    `run_timeout_s`; the grace covers the work around it (start event, input, finish).
    """
    stale = (Run.status == "running") & (
        Run.locked_at < func.now() - timedelta(seconds=run_timeout_s + reap_grace_s)
    )
    failed = (
        await session.execute(
            update(Run)
            .where(stale, Run.attempts >= max_attempts)
            .values(
                status="failed", error="worker lost the run too many times", finished_at=func.now()
            )
            .returning(Run.id, Run.ticket_id)
        )
    ).all()
    await reject_pending_approvals(session, [run_id for run_id, _ in failed])
    requeued = await session.execute(
        update(Run)
        .where(stale, Run.attempts < max_attempts)
        .values(status="queued", locked_by=None, locked_at=None)
        .returning(Run.id)
    )
    for run_id, ticket_id in failed:
        await session.execute(update(Ticket).where(Ticket.id == ticket_id).values(status="failed"))
        session.add(
            RunEvent(run_id=run_id, type="run.failed", payload={"error": "worker lost the run"})
        )
    await session.commit()
    return len(failed) + len(requeued.all())
