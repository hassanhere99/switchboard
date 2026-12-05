import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query
from sqlalchemy import func, select, update

from switchboard.api.deps import Operator, Session
from switchboard.api.schemas import ApprovalOut, Decision
from switchboard.models import Approval, Run, RunEvent, Ticket

router = APIRouter(tags=["approvals"])


@router.get("/approvals")
async def list_approvals(
    session: Session,
    status: Literal["pending", "approved", "rejected"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ApprovalOut]:
    query = select(Approval).order_by(Approval.created_at, Approval.id).limit(limit)
    if status is not None:
        query = query.where(Approval.status == status)
    return [ApprovalOut.model_validate(a) for a in await session.scalars(query)]


@router.post("/approvals/{approval_id}/decision")
async def decide(
    approval_id: uuid.UUID,
    body: Decision,
    session: Session,
    operator: Operator,
    x_operator: Annotated[str | None, Header(max_length=100)] = None,
) -> ApprovalOut:
    """Record the decision once and, if it was the run's last open approval, requeue the run."""
    decided = await session.scalar(
        update(Approval)
        .where(Approval.id == approval_id, Approval.status == "pending")
        .values(
            status="approved" if body.approved else "rejected",
            decision_reason=body.reason,
            decided_by=x_operator or operator,
            decided_at=func.now(),
        )
        .returning(Approval)
    )
    if decided is None:
        exists = await session.scalar(select(Approval.id).where(Approval.id == approval_id))
        raise HTTPException(404 if exists is None else 409, "approval not found or already decided")
    session.add(
        RunEvent(
            run_id=decided.run_id,
            type="approval.decided",
            payload={
                "approval_id": str(decided.id),
                "approved": body.approved,
                "reason": body.reason,
            },
        )
    )
    # Concurrent decisions on one run's approvals, and a worker parking the run, are ordered by
    # this lock: the last one to take it sees every other decision and requeues the run.
    await session.execute(select(Run.id).where(Run.id == decided.run_id).with_for_update())
    pending = await session.scalar(
        select(func.count())
        .select_from(Approval)
        .where(Approval.run_id == decided.run_id, Approval.status == "pending")
    )
    if not pending:
        requeued = await session.scalar(
            update(Run)
            .where(Run.id == decided.run_id, Run.status == "awaiting_approval")
            .values(status="queued", attempts=0)
            .returning(Run.id)
        )
        if requeued is not None:
            await session.execute(
                update(Ticket).where(Ticket.id == decided.ticket_id).values(status="open")
            )
    await session.commit()
    return ApprovalOut.model_validate(decided)
