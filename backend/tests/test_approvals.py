import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.agents.fake import FakeChatModel, scripted
from switchboard.events import emit_event
from switchboard.kb.embeddings import EMBEDDING_DIM
from switchboard.models import (
    Approval,
    Customer,
    CustomerMemory,
    Order,
    Refund,
    Run,
    RunEvent,
    Ticket,
)
from switchboard.worker.queue import finish_run, pause_run

WorkOnce = Callable[[], Awaitable[Run | None]]

MAYA = "maya.chen@brightlane.io"
DANIEL = "daniel.okafor@okaforlogistics.com"
SMALL_ORDER = "0d000000-0000-4000-8000-000000000001"  # 49.00, under the auto-refund limit
LARGE_ORDER = "0d000000-0000-4000-8000-000000000003"  # 75.00, over it
OLD_ORDER = "0d000000-0000-4000-8000-000000000002"  # 49.00, placed 35 days ago


async def submit(client: AsyncClient, message: str, email: str = MAYA) -> tuple[str, str]:
    body = {"customer_email": email, "subject": "Help", "message": message}
    created = (await client.post("/api/tickets", json=body)).json()
    return created["ticket"]["id"], created["run"]["id"]


async def event_types(session: AsyncSession, run_id: str) -> list[str]:
    query = select(RunEvent.type).where(RunEvent.run_id == uuid.UUID(run_id)).order_by(RunEvent.id)
    return list((await session.scalars(query)).all())


async def pending(client: AsyncClient) -> list[dict[str, object]]:
    response = await client.get("/api/approvals", params={"status": "pending"})
    return list(response.json())


async def decide(
    client: AsyncClient, approval: object, approved: bool, reason: str = ""
) -> dict[str, object]:
    response = await client.post(
        f"/api/approvals/{approval}/decision", json={"approved": approved, "reason": reason}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


async def refunds(session: AsyncSession) -> list[Refund]:
    """Refunds made by tools; the seed data has refunds of its own."""
    query = select(Refund).where(Refund.idempotency_key.not_like("seed:%"))
    return list((await session.scalars(query)).all())


async def status_of(client: AsyncClient, run_id: str) -> str:
    return str((await client.get(f"/api/runs/{run_id}")).json()["status"])


async def test_small_refund_is_issued_without_approval(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Please refund order {SMALL_ORDER}")
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    assert await pending(client) == []
    [refund] = await refunds(session)
    assert (str(refund.order_id), refund.amount_cents) == (SMALL_ORDER, 4900)
    order = await session.get_one(Order, uuid.UUID(SMALL_ORDER))
    assert (order.refunded_cents, order.status) == (4900, "refunded")
    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert "Refunded 49.00" in detail["messages"][-1]["content"]


async def test_large_refund_waits_for_approval_then_runs_once(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()

    assert await status_of(client, run_id) == "awaiting_approval"
    assert (await client.get(f"/api/tickets/{ticket_id}")).json()["status"] == "awaiting_approval"
    assert await refunds(session) == []
    [approval] = await pending(client)
    assert approval["action"] == "issue_refund"
    assert approval["payload"]["amount_cents"] == 7500  # type: ignore[index]
    assert await event_types(session, run_id) == [
        "run.started",
        "agent.routed",
        "tool.called",
        "tool.result",
        "tool.called",
        "approval.requested",
    ]
    assert await work_once() is None

    decided = await decide(client, approval["id"], True, "Customer was double charged")
    assert (decided["status"], decided["decided_by"]) == ("approved", "operator")
    assert await status_of(client, run_id) == "queued"
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    [refund] = await refunds(session)
    assert refund.amount_cents == 7500
    order = await session.get_one(Order, uuid.UUID(LARGE_ORDER))
    assert (order.refunded_cents, order.status) == (7500, "refunded")
    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert detail["status"] == "resolved"
    assert "Refunded 75.00" in detail["messages"][-1]["content"]
    types = await event_types(session, run_id)
    assert types.count("approval.requested") == 1
    assert types[5:] == [
        "approval.requested",
        "approval.decided",
        "run.resumed",
        "tool.result",
        "agent.routed",
        "message.created",
        "run.completed",
    ]


async def test_rejected_refund_is_not_made_and_the_customer_is_told(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()
    [approval] = await pending(client)
    await decide(client, approval["id"], False, "Outside the refund window")
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    assert await refunds(session) == []
    order = await session.get_one(Order, uuid.UUID(LARGE_ORDER))
    assert (order.refunded_cents, order.status) == (0, "paid")
    reply = (await client.get(f"/api/tickets/{ticket_id}")).json()["messages"][-1]["content"]
    assert reply == "Rejected by operator: Outside the refund window"
    assert (await client.get(f"/api/tickets/{ticket_id}")).json()["status"] == "resolved"


async def test_run_resumed_twice_still_refunds_once(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker dies after the refund committed but before the graph moved on."""
    ticket_id, run_id = await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()
    [approval] = await pending(client)
    await decide(client, approval["id"], True)

    real_emit = emit_event

    async def crash_after_effect(run: uuid.UUID, type: str, payload: dict[str, object]) -> None:
        if type == "tool.result":
            raise RuntimeError("worker died")
        await real_emit(run, type, payload)

    with monkeypatch.context() as patch:
        patch.setattr("switchboard.agents.specialists.emit_event", crash_after_effect)
        await work_once()
    assert await status_of(client, run_id) == "failed"
    assert len(await refunds(session)) == 1

    await session.execute(Run.__table__.update().values(status="queued"))
    await session.commit()
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    [refund] = await refunds(session)
    assert refund.idempotency_key.startswith(f"{run_id}:")
    order = await session.get_one(Order, uuid.UUID(LARGE_ORDER))
    assert order.refunded_cents == 7500
    reply = (await client.get(f"/api/tickets/{ticket_id}")).json()["messages"][-1]["content"]
    assert "Refunded 75.00" in reply
    assert len((await session.scalars(select(Approval))).all()) == 1
    assert (await event_types(session, run_id)).count("approval.requested") == 1


async def test_refund_above_what_is_refundable_is_refused_before_any_approval(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Refund $100 of order {LARGE_ORDER}")
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    assert await refunds(session) == []
    assert (await session.scalars(select(Approval))).all() == []
    reply = (await client.get(f"/api/tickets/{ticket_id}")).json()["messages"][-1]["content"]
    assert "only 75.00 of this order is still refundable" in reply


async def test_refund_of_another_customers_order_is_refused(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    daniel = (await session.scalars(select(Customer).where(Customer.email == DANIEL))).one()
    theirs = (await session.scalars(select(Order).where(Order.customer_id == daniel.id))).first()
    assert theirs is not None
    await submit(client, f"Please refund order {theirs.id}")
    await work_once()

    assert await refunds(session) == []
    assert (await session.scalars(select(Approval))).all() == []


async def test_refund_asked_again_after_it_was_made_is_refused(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    await submit(client, f"Please refund order {SMALL_ORDER}")
    await work_once()
    ticket_id, _ = await submit(client, f"Please refund $10 of order {SMALL_ORDER}")
    await work_once()

    assert len(await refunds(session)) == 1
    reply = (await client.get(f"/api/tickets/{ticket_id}")).json()["messages"][-1]["content"]
    assert "only 0.00 of this order is still refundable" in reply


async def test_delete_account_always_needs_approval_and_anonymises(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    maya = (await session.scalars(select(Customer).where(Customer.email == MAYA))).one()
    session.add(
        CustomerMemory(
            customer_id=maya.id, content="Prefers email", embedding=[0.0] * EMBEDDING_DIM
        )
    )
    await session.commit()
    ticket_id, run_id = await submit(client, "Please delete my account")
    await work_once()

    assert await status_of(client, run_id) == "awaiting_approval"
    [approval] = await pending(client)
    assert approval["action"] == "delete_account"
    await session.refresh(maya)
    assert maya.deleted_at is None

    await decide(client, approval["id"], True, "Verified by phone")
    await work_once()

    await session.refresh(maya)
    assert maya.deleted_at is not None
    assert maya.email == f"deleted-{maya.id}@deleted.invalid"
    assert maya.name == "Deleted customer"
    assert (await session.scalars(select(CustomerMemory))).all() == []
    # Tickets, orders and refunds stay for audit.
    assert await session.get(Ticket, uuid.UUID(ticket_id)) is not None
    assert (await session.scalars(select(Order).where(Order.customer_id == maya.id))).all()
    reply = (await client.get(f"/api/tickets/{ticket_id}")).json()["messages"][-1]["content"]
    assert "account has been deleted" in reply
    assert MAYA not in [c["email"] for c in (await client.get("/api/customers")).json()]
    follow_up = await client.post(f"/api/tickets/{ticket_id}/messages", json={"content": "hi"})
    assert follow_up.status_code == 409
    missing = await client.post(
        "/api/tickets", json={"customer_email": MAYA, "subject": "s", "message": "m"}
    )
    assert missing.status_code == 404


async def test_rejected_delete_account_leaves_the_account(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    await submit(client, "Please delete my account")
    await work_once()
    [approval] = await pending(client)
    await decide(client, approval["id"], False, "Could not verify the requester")
    await work_once()

    maya = (await session.scalars(select(Customer).where(Customer.email == MAYA))).one()
    assert maya.deleted_at is None


async def test_decision_can_only_be_made_once(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()
    [approval] = await pending(client)
    url = f"/api/approvals/{approval['id']}/decision"
    first = await client.post(
        url, json={"approved": True, "reason": "ok"}, headers={"X-Operator": "dana"}
    )
    second = await client.post(url, json={"approved": False, "reason": "no"})
    unknown = await client.post(
        f"/api/approvals/{uuid.uuid4()}/decision", json={"approved": True, "reason": ""}
    )

    assert (first.status_code, second.status_code, unknown.status_code) == (200, 409, 404)
    assert first.json()["decided_by"] == "dana"
    decided = (await client.get("/api/approvals", params={"status": "approved"})).json()
    assert [(a["decided_by"], a["decision_reason"]) for a in decided] == [("dana", "ok")]
    assert await pending(client) == []
    assert (await client.get("/api/approvals", params={"status": "nope"})).status_code == 422
    assert len((await client.get("/api/approvals")).json()) == 1


async def test_run_whose_approval_is_still_open_goes_back_to_waiting(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()
    await session.execute(Run.__table__.update().values(status="queued"))
    await session.commit()
    await work_once()

    assert await status_of(client, run_id) == "awaiting_approval"
    assert (await client.get(f"/api/tickets/{ticket_id}")).json()["status"] == "awaiting_approval"
    assert "run.resumed" not in await event_types(session, run_id)
    assert await refunds(session) == []


async def test_decision_made_before_the_worker_parks_the_run_requeues_it(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The approval row exists before the graph pauses, so an operator can be faster than that."""

    async def decide_then_park(*args: Any) -> Any:
        [approval] = await pending(client)
        await decide(client, approval["id"], True)
        return await pause_run(*args)

    monkeypatch.setattr("switchboard.worker.run.pause_run", decide_then_park)
    _, run_id = await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()
    assert await status_of(client, run_id) == "queued"
    monkeypatch.undo()
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    assert len(await refunds(session)) == 1


DANIEL_ORDERS = ("0d000000-0000-4000-8000-000000000004", "0d000000-0000-4000-8000-000000000006")


async def two_refunds_in_one_message(
    client: AsyncClient, work_once: WorkOnce, monkeypatch: pytest.MonkeyPatch
) -> str:
    calls = [
        {
            "name": "issue_refund",
            "id": f"call-{n}",
            "args": {"order_id": order, "amount_cents": 6000, "reason": "duplicate"},
        }
        for n, order in enumerate(DANIEL_ORDERS)
    ]
    replies = scripted(AIMessage("", tool_calls=calls), AIMessage("Both refunds are handled."))
    monkeypatch.setattr(
        "switchboard.agents.specialists.get_chat_model",
        lambda role: FakeChatModel(responder=replies),
    )
    _, run_id = await submit(client, "Please refund my two duplicate orders", DANIEL)
    await work_once()
    return run_id


async def test_two_gated_calls_in_one_message_are_each_decided_and_run_once(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = await two_refunds_in_one_message(client, work_once, monkeypatch)

    assert await status_of(client, run_id) == "awaiting_approval"
    first, second = await pending(client)
    await decide(client, first["id"], True)
    # One decision is not enough: the run waits for all of them and is resumed once.
    assert await status_of(client, run_id) == "awaiting_approval"
    assert await work_once() is None
    await decide(client, second["id"], False, "Not a duplicate")
    assert await status_of(client, run_id) == "queued"
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    [refund] = await refunds(session)
    assert str(refund.order_id) == first["payload"]["order_id"]  # type: ignore[index]
    types = await event_types(session, run_id)
    assert types.count("run.resumed") == 1
    assert types.count("approval.requested") == 2


async def test_two_gated_calls_both_approved_make_two_refunds(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id = await two_refunds_in_one_message(client, work_once, monkeypatch)
    for approval in await pending(client):
        await decide(client, approval["id"], True)
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    assert sorted(str(r.order_id) for r in await refunds(session)) == sorted(DANIEL_ORDERS)


async def test_failed_run_rejects_its_open_approvals_and_the_ticket_moves_on(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Please refund order {LARGE_ORDER}")
    await work_once()
    [approval] = await pending(client)

    await session.execute(
        Run.__table__.update().values(
            status="running", locked_by="test-worker", locked_at=func.now()
        )
    )
    await session.commit()
    run = await session.get_one(Run, uuid.UUID(run_id))
    await finish_run(session, run, "test-worker", "failed", (0, 0, Decimal(0)), "boom")

    assert await pending(client) == []
    [rejected] = (await client.get("/api/approvals", params={"status": "rejected"})).json()
    assert (rejected["id"], rejected["decided_by"], rejected["decision_reason"]) == (
        approval["id"],
        "system",
        "Run failed",
    )
    late = await client.post(
        f"/api/approvals/{approval['id']}/decision", json={"approved": True, "reason": ""}
    )
    assert late.status_code == 409

    reply = await client.post(
        f"/api/tickets/{ticket_id}/messages", json={"content": f"Please refund order {SMALL_ORDER}"}
    )
    new_run_id = reply.json()["run"]["id"]
    await work_once()

    assert await status_of(client, new_run_id) == "succeeded"
    assert "run.resumed" not in await event_types(session, new_run_id)
    assert await pending(client) == []
    [refund] = await refunds(session)
    assert (str(refund.order_id), refund.amount_cents) == (SMALL_ORDER, 4900)
    large = await session.get_one(Order, uuid.UUID(LARGE_ORDER))
    assert large.refunded_cents == 0
    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert "Refunded 49.00" in detail["messages"][-1]["content"]


async def test_refund_outside_the_30_day_window_is_refused(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, f"Please refund order {OLD_ORDER}")
    await work_once()

    assert await status_of(client, run_id) == "succeeded"
    assert await refunds(session) == []
    assert await pending(client) == []
    reply = (await client.get(f"/api/tickets/{ticket_id}")).json()["messages"][-1]["content"]
    assert "outside the refund window" in reply
    assert "escalate" in reply
