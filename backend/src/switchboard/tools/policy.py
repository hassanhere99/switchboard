import uuid
from typing import Any

from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from switchboard.config import get_settings
from switchboard.db import get_sessionmaker
from switchboard.models import Approval, RunEvent

ALWAYS_APPROVED_ACTIONS = {"delete_account"}


def requires_approval(action: str, payload: dict[str, Any]) -> bool:
    if action in ALWAYS_APPROVED_ACTIONS:
        return True
    if action == "issue_refund":
        return int(payload["amount_cents"]) > get_settings().auto_refund_limit_cents
    return False


async def await_approval(
    run_id: uuid.UUID,
    ticket_id: uuid.UUID,
    tool_call_id: str,
    action: str,
    payload: dict[str, Any],
) -> str | None:
    """Hold a side-effecting tool call until an operator decides on it.

    Returns None when the call may proceed (no approval needed, or approved) and the message for
    the model when it was rejected. The graph pauses at `interrupt` until the run is resumed.

    The tool node runs again from the top on every resume, so this must be repeatable: the
    approval row is keyed by (run_id, tool_call_id) and `approval.requested` is written in the
    same transaction as the insert, so only the first pass announces it.
    """
    if not requires_approval(action, payload):
        return None
    async with get_sessionmaker()() as session:
        inserted = await session.scalar(
            insert(Approval)
            .values(
                run_id=run_id,
                ticket_id=ticket_id,
                tool_call_id=tool_call_id,
                action=action,
                payload=payload,
            )
            .on_conflict_do_nothing(index_elements=["run_id", "tool_call_id"])
            .returning(Approval.id)
        )
        if inserted is not None:
            session.add(
                RunEvent(
                    run_id=run_id,
                    type="approval.requested",
                    payload={"approval_id": str(inserted), "action": action, "payload": payload},
                )
            )
        await session.commit()
        approval = await session.scalar(_approval(run_id, tool_call_id))
    assert approval is not None
    if approval.status == "pending":
        interrupt({"approval_id": str(approval.id)})
        # The decision is read back instead of taken from interrupt()'s return value: when one AI
        # message makes several gated calls, LangGraph hands resume values to interrupt() calls
        # in call order, which does not follow the tool calls.
        async with get_sessionmaker()() as session:
            approval = await session.scalar(_approval(run_id, tool_call_id))
        assert approval is not None
        if approval.status == "pending":
            raise RuntimeError(f"run resumed without a decision on approval {approval.id}")
    if approval.status == "rejected":
        return f"Rejected by operator: {approval.decision_reason or 'no reason given'}"
    return None


def _approval(run_id: uuid.UUID, tool_call_id: str) -> Any:
    return select(Approval).where(Approval.run_id == run_id, Approval.tool_call_id == tool_call_id)
