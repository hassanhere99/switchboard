import uuid
from collections.abc import Awaitable, Callable

import pytest
import structlog
import structlog.testing
from httpx import AsyncClient
from langchain_core.messages import AIMessage, BaseMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.agents.fake import FakeChatModel, scripted, tool_call
from switchboard.config import get_settings
from switchboard.kb.embeddings import embed_texts
from switchboard.models import Customer, Message, Run, RunEvent, Ticket

WorkOnce = Callable[[], Awaitable[Run | None]]


async def submit(client: AsyncClient, session: AsyncSession, message: str) -> tuple[str, str]:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    body = {"customer_email": email, "subject": "Help", "message": message}
    created = (await client.post("/api/tickets", json=body)).json()
    return created["ticket"]["id"], created["run"]["id"]


async def event_types(session: AsyncSession, run_id: str) -> list[str]:
    query = select(RunEvent.type).where(RunEvent.run_id == uuid.UUID(run_id)).order_by(RunEvent.id)
    return list((await session.scalars(query)).all())


async def test_run_answers_from_the_knowledge_base(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, run_id = await submit(client, session, "What is your refund policy?")

    assert await work_once() is not None

    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert [m["role"] for m in detail["messages"]] == ["customer", "agent"]
    assert "refund" in detail["messages"][1]["content"].lower()
    assert detail["status"] == "resolved"
    assert detail["latest_run"]["status"] == "succeeded"
    assert await event_types(session, run_id) == [
        "run.started",
        "agent.routed",
        "tool.called",
        "tool.result",
        "agent.routed",
        "message.created",
        "run.completed",
    ]


async def test_run_accounts_tokens_and_cost(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    _, run_id = await submit(client, session, "How do I reset my password?")
    await work_once()
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert run["input_tokens"] > 0 and run["output_tokens"] > 0
    assert run["cost_usd"] > 0


async def test_tool_events_carry_the_call_and_result(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    _, run_id = await submit(client, session, "How do I export my data?")
    await work_once()
    events = (
        await session.scalars(select(RunEvent).where(RunEvent.run_id == uuid.UUID(run_id)))
    ).all()
    called = next(e for e in events if e.type == "tool.called")
    result = next(e for e in events if e.type == "tool.result")
    assert called.payload["tool"] == "search_kb"
    assert called.payload["args"] == {"query": "How do I export my data?"}
    assert result.payload["tool_call_id"] == called.payload["tool_call_id"]
    assert result.payload["ok"] is True


async def test_escalation_marks_ticket_escalated(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    ticket_id, _ = await submit(client, session, "I want to talk to a human please")
    await work_once()
    detail = (await client.get(f"/api/tickets/{ticket_id}")).json()
    assert detail["status"] == "escalated"
    assert detail["messages"][-1]["role"] == "agent"


async def test_tools_use_the_ticket_customer_not_llm_arguments(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = uuid.uuid4()
    replies = scripted(
        tool_call("get_customer_profile", customer_id=str(other)),
        AIMessage("done"),
    )
    monkeypatch.setattr(
        "switchboard.agents.specialists.get_chat_model",
        lambda role: FakeChatModel(responder=replies),
    )
    customer = (await session.scalars(select(Customer).limit(1))).one()
    await submit(client, session, "who am I?")
    await work_once()
    tool_message = (
        await session.scalars(select(RunEvent).where(RunEvent.type == "tool.result"))
    ).one()
    assert customer.email in tool_message.payload["summary"]


async def test_failing_graph_marks_run_and_ticket_failed(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(
        "switchboard.agents.specialists.get_chat_model", lambda role: FakeChatModel(responder=boom)
    )
    ticket_id, run_id = await submit(client, session, "hello")
    await work_once()

    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert (run["status"], run["error"]) == ("failed", "model unavailable")
    assert (await client.get(f"/api/tickets/{ticket_id}")).json()["status"] == "failed"
    assert (await event_types(session, run_id))[-1] == "run.failed"


async def test_run_timeout_fails_the_run(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUN_TIMEOUT_S", "0")
    get_settings.cache_clear()
    _, run_id = await submit(client, session, "hello")
    await work_once()
    monkeypatch.undo()
    get_settings.cache_clear()
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert (run["status"], run["error"]) == ("failed", "TimeoutError")


async def test_follow_up_run_sees_earlier_conversation(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket_id, _ = await submit(client, session, "What is your refund policy?")
    await work_once()

    seen: list[list[BaseMessage]] = []

    def spy(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        seen.append(messages)
        return AIMessage("ok")

    monkeypatch.setattr(
        "switchboard.agents.specialists.get_chat_model", lambda role: FakeChatModel(responder=spy)
    )
    await client.post(
        f"/api/tickets/{ticket_id}/messages", json={"content": "and for annual plans?"}
    )
    await work_once()

    texts = [m.text for m in seen[0]]
    assert any("refund policy" in t for t in texts)
    assert texts[-1] == "and for annual plans?"
    roles = [m.role for m in (await session.scalars(select(Message).order_by(Message.created_at)))]
    assert roles == ["customer", "agent", "customer", "agent"]


async def test_retried_run_does_not_duplicate_the_reply(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    _, run_id = await submit(client, session, "How do I reset my password?")
    await work_once()
    await session.execute(
        Run.__table__.update().where(Run.id == uuid.UUID(run_id)).values(status="queued")
    )
    await session.commit()
    await work_once()
    agent_messages = (await session.scalars(select(Message).where(Message.role == "agent"))).all()
    assert len(agent_messages) == 1
    assert (await session.get_one(Ticket, agent_messages[0].ticket_id)).status == "resolved"


async def test_log_lines_inside_tools_carry_the_run_ids(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, object]] = []
    real_embed = embed_texts

    async def embed_spy(texts: list[str]) -> list[list[float]]:
        seen.append(structlog.contextvars.get_contextvars())
        return await real_embed(texts)

    monkeypatch.setattr("switchboard.tools.kb.embed_texts", embed_spy)
    ticket_id, run_id = await submit(client, session, "How do I export my data?")
    await work_once()

    assert seen[0] == {"run_id": run_id, "ticket_id": ticket_id, "attempt": 1}
    assert structlog.contextvars.get_contextvars() == {}


async def test_run_end_is_logged_once_with_duration_tokens_and_cost(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await submit(client, session, "How do I export my data?")
    # The module logger may already be bound to the configured processors.
    monkeypatch.setattr("switchboard.worker.run.log", structlog.get_logger())
    with structlog.testing.capture_logs() as logs:
        await work_once()

    [finished] = [entry for entry in logs if entry["event"] == "run finished"]
    assert finished["status"] == "succeeded"
    assert finished["duration_ms"] >= 0
    assert finished["input_tokens"] > 0 and finished["output_tokens"] > 0
    assert finished["cost_usd"] > 0
