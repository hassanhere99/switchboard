import uuid
from collections.abc import Awaitable, Callable

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.agents.fake import FakeChatModel, keyword_responder, tool_call
from switchboard.agents.graph import Graph
from switchboard.config import get_settings
from switchboard.models import Customer, Message, Order, Run, RunEvent

WorkOnce = Callable[[], Awaitable[Run | None]]

MAYA = "maya.chen@brightlane.io"
DANIEL = "daniel.okafor@okaforlogistics.com"


async def submit(client: AsyncClient, message: str, email: str = MAYA) -> tuple[str, str]:
    body = {"customer_email": email, "subject": "Help", "message": message}
    created = (await client.post("/api/tickets", json=body)).json()
    return created["ticket"]["id"], created["run"]["id"]


async def events(session: AsyncSession, run_id: str, type: str) -> list[RunEvent]:
    query = select(RunEvent).where(RunEvent.run_id == uuid.UUID(run_id), RunEvent.type == type)
    return list((await session.scalars(query.order_by(RunEvent.id))).all())


async def routes(session: AsyncSession, run_id: str) -> list[str]:
    return [e.payload["route"] for e in await events(session, run_id, "agent.routed")]


async def tools_called(session: AsyncSession, run_id: str) -> list[str]:
    return [e.payload["tool"] for e in await events(session, run_id, "tool.called")]


async def agent_reply(client: AsyncClient, ticket_id: str) -> str:
    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert detail["messages"][-1]["role"] == "agent"
    return str(detail["messages"][-1]["content"])


@pytest.mark.parametrize(
    ("message", "route", "tool"),
    [
        ("Why was I charged twice this month?", "billing", "list_orders"),
        ("Please change my email to maya.new@brightlane.io", "account", "update_email"),
        ("How do I export my data?", "knowledge", "search_kb"),
        ("What is your refund policy?", "knowledge", "search_kb"),
        ("Let me talk to a real person", "knowledge", "escalate_to_human"),
    ],
)
async def test_ticket_is_routed_to_the_right_specialist(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    message: str,
    route: str,
    tool: str,
) -> None:
    ticket_id, run_id = await submit(client, message)
    await work_once()

    assert await routes(session, run_id) == [route, "respond"]
    assert await tools_called(session, run_id) == [tool]
    assert (await events(session, run_id, "agent.routed"))[0].payload["reason"]
    await agent_reply(client, ticket_id)


async def test_update_email_changes_the_account_and_is_confirmed(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, _ = await submit(client, "Please change my email to maya.new@brightlane.io")
    await work_once()

    assert "maya.new@brightlane.io" in await agent_reply(client, ticket_id)
    emails = set((await session.scalars(select(Customer.email))).all())
    assert "maya.new@brightlane.io" in emails and MAYA not in emails


async def test_update_email_refuses_an_address_of_another_account(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, _ = await submit(client, f"Please change my email to {DANIEL}")
    await work_once()

    assert "already used" in await agent_reply(client, ticket_id)
    assert MAYA in set((await session.scalars(select(Customer.email))).all())


async def test_billing_lists_only_the_customers_own_orders(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, _ = await submit(client, "Which orders do I have?")
    await work_once()

    reply = await agent_reply(client, ticket_id)
    maya = (await session.scalars(select(Customer).where(Customer.email == MAYA))).one()
    mine = (await session.scalars(select(Order).where(Order.customer_id == maya.id))).all()
    others = (await session.scalars(select(Order).where(Order.customer_id != maya.id))).all()
    assert mine and all(str(o.id) in reply for o in mine)
    assert not any(str(o.id) in reply for o in others)


async def test_billing_cannot_read_another_customers_order(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    daniel = (await session.scalars(select(Customer).where(Customer.email == DANIEL))).one()
    theirs = (await session.scalars(select(Order).where(Order.customer_id == daniel.id))).first()
    assert theirs is not None
    ticket_id, run_id = await submit(client, f"What is the status of order {theirs.id}?")
    await work_once()

    result = (await events(session, run_id, "tool.result"))[0]
    assert result.payload["summary"] == "No matching orders found for this customer."
    reply = await agent_reply(client, ticket_id)
    assert "No matching orders" in reply
    assert f"{theirs.amount_cents / 100:.2f}" not in reply


async def test_specialists_only_get_their_own_tools(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound: dict[str, list[str]] = {}

    def spy(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        bound[str(len(bound))] = tools
        return AIMessage("ok")

    monkeypatch.setattr(
        "switchboard.agents.specialists.get_chat_model", lambda role: FakeChatModel(responder=spy)
    )
    for message in ("Why was I charged twice?", "Change my email please", "How do I export data?"):
        await submit(client, message)
        await work_once()
        await session.execute(Run.__table__.update().values(status="succeeded"))
        await session.commit()

    assert list(bound.values()) == [
        ["list_orders", "issue_refund", "get_customer_profile", "escalate_to_human"],
        ["update_email", "delete_account", "get_customer_profile", "escalate_to_human"],
        ["search_kb", "get_customer_profile", "escalate_to_human"],
    ]


async def test_hop_limit_forces_respond(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    always_knowledge = FakeChatModel(
        responder=lambda m, t: tool_call("Route", route="knowledge", reason="needs docs")
    )
    monkeypatch.setattr(
        "switchboard.agents.supervisor.get_chat_model", lambda role: always_knowledge
    )
    ticket_id, run_id = await submit(client, "How do I export my data?")
    await work_once()

    assert await routes(session, run_id) == ["knowledge"] * get_settings().max_hops + ["respond"]
    assert (await events(session, run_id, "agent.routed"))[-1].payload["reason"] == (
        "Hop limit reached."
    )
    await agent_reply(client, ticket_id)


async def test_hops_start_again_for_every_run(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAX_HOPS", "2")
    get_settings.cache_clear()
    ticket_id, first = await submit(client, "How do I export my data?")
    await work_once()
    second = (
        await client.post(f"/api/tickets/{ticket_id}/messages", json={"content": "And billing?"})
    ).json()["run"]["id"]
    await work_once()
    monkeypatch.undo()
    get_settings.cache_clear()

    assert await routes(session, first) == ["knowledge", "respond"]
    assert await routes(session, second) == ["billing", "respond"]


async def test_follow_up_keeps_context_through_the_checkpointer(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket_id, _ = await submit(client, "What is your refund policy?")
    await work_once()

    seen: list[list[BaseMessage]] = []

    def spy(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        seen.append(messages)
        return AIMessage("It depends on the plan.")

    monkeypatch.setattr(
        "switchboard.agents.graph.get_chat_model", lambda role: FakeChatModel(responder=spy)
    )
    await client.post(f"/api/tickets/{ticket_id}/messages", json={"content": "and for annual?"})
    await work_once()

    texts = [m.text for m in seen[0]]
    assert any("refund policy" in t for t in texts)
    assert "and for annual?" in texts
    roles = [m.role for m in (await session.scalars(select(Message).order_by(Message.created_at)))]
    assert roles == ["customer", "agent", "customer", "agent"]


async def test_reclaimed_run_continues_from_its_checkpoint(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crashed = False

    def crash_once(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        nonlocal crashed
        if not crashed:
            crashed = True
            raise RuntimeError("worker died")
        return AIMessage("Your orders look fine.")

    monkeypatch.setattr(
        "switchboard.agents.specialists.get_chat_model",
        lambda role: FakeChatModel(responder=crash_once),
    )
    ticket_id, run_id = await submit(client, "Where is my order?")
    await work_once()
    assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "failed"

    await session.execute(Run.__table__.update().values(status="queued"))
    await session.commit()
    await work_once()

    assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "succeeded"
    assert await routes(session, run_id) == ["billing", "respond"]
    assert await agent_reply(client, ticket_id) == "Your orders look fine."
    human = [m.role for m in (await session.scalars(select(Message)))]
    assert human == ["customer", "agent"]


async def test_supervisor_and_respond_never_end_the_conversation_with_an_assistant_message(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    graph: Graph,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Current Anthropic models reject a conversation whose last message is the assistant's."""
    last_messages: dict[str, list[BaseMessage]] = {"supervisor": [], "respond": []}

    def recording(name: str) -> Callable[[str], FakeChatModel]:
        def responder(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
            last_messages[name].append(messages[-1])
            return keyword_responder(messages, tools)

        return lambda role: FakeChatModel(responder=responder)

    monkeypatch.setattr("switchboard.agents.supervisor.get_chat_model", recording("supervisor"))
    monkeypatch.setattr("switchboard.agents.graph.get_chat_model", recording("respond"))
    ticket_id, run_id = await submit(client, "How do I export my data?")
    await work_once()

    # The supervisor runs twice: once on the customer's message, once after the specialist's answer.
    assert len(last_messages["supervisor"]) == 2 and len(last_messages["respond"]) == 1
    assert all(isinstance(m, HumanMessage) for m in sum(last_messages.values(), []))
    assert await routes(session, run_id) == ["knowledge", "respond"]
    await agent_reply(client, ticket_id)
    state = await graph.aget_state({"configurable": {"thread_id": ticket_id}})
    assert not any(m.additional_kwargs.get("transient") for m in state.values["messages"])
