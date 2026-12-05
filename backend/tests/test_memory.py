import uuid
from collections.abc import Awaitable, Callable

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.agents.fake import FakeChatModel, keyword_responder
from switchboard.memory.extract import clean_facts, store_memories
from switchboard.memory.retrieve import relevant_memories
from switchboard.models import Customer, CustomerMemory, Run, Ticket

WorkOnce = Callable[[], Awaitable[Run | None]]

MAYA = "maya.chen@brightlane.io"
DANIEL = "daniel.okafor@okaforlogistics.com"
PREFERENCE = "I prefer invoices as PDF by email."
TEAM = "My team has five engineers."


async def submit(client: AsyncClient, message: str, email: str = MAYA) -> str:
    body = {"customer_email": email, "subject": "Help", "message": message}
    return str((await client.post("/api/tickets", json=body)).json()["run"]["id"])


async def memories_of(session: AsyncSession, email: str) -> list[str]:
    query = (
        select(CustomerMemory.content)
        .join(Customer)
        .where(Customer.email == email)
        .order_by(CustomerMemory.created_at, CustomerMemory.content)
    )
    return list((await session.scalars(query)).all())


async def customer_id(session: AsyncSession, email: str) -> uuid.UUID:
    return (await session.scalars(select(Customer.id).where(Customer.email == email))).one()


async def new_run(session: AsyncSession, customer: uuid.UUID) -> uuid.UUID:
    ticket = Ticket(customer_id=customer, subject="Help")
    session.add(ticket)
    await session.flush()
    run = Run(ticket_id=ticket.id)
    session.add(run)
    await session.commit()
    return run.id


@pytest.fixture
def prompts_seen(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """System prompts that carried memories, as the model saw them."""
    seen: list[str] = []

    def responder(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        seen.extend(
            m.text
            for m in messages
            if isinstance(m, SystemMessage) and "Notes from earlier tickets" in m.text
        )
        return keyword_responder(messages, tools)

    monkeypatch.setattr(
        "switchboard.agents.llm.FakeChatModel", lambda: FakeChatModel(responder=responder)
    )
    return seen


async def test_memories_are_written_after_a_run(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    run_id = await submit(client, f"How do I export my data? {PREFERENCE} {TEAM}")
    await work_once()

    assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "succeeded"
    assert await memories_of(session, MAYA) == [PREFERENCE, TEAM]
    sources = (await session.scalars(select(CustomerMemory.source_run_id))).all()
    assert set(sources) == {uuid.UUID(run_id)}


async def test_a_fact_is_not_stored_twice(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    await submit(client, f"How do I export my data? {PREFERENCE}")
    await work_once()
    await submit(client, f"How do I export my data? {PREFERENCE}")
    await work_once()

    assert await memories_of(session, MAYA) == [PREFERENCE]


async def test_similar_facts_are_skipped_and_different_ones_kept(
    session: AsyncSession, seeded: None
) -> None:
    maya = await customer_id(session, MAYA)
    first = "Customer prefers to receive monthly invoices by email as PDF attachments"
    similar = "Customer prefers to receive monthly invoices by email as PDF"
    different = "Customer runs nightly exports through the API"

    assert await store_memories(maya, await new_run(session, maya), [first]) == 1
    assert (
        await store_memories(maya, await new_run(session, maya), [similar, different, different])
        == 1
    )
    assert await memories_of(session, MAYA) == [first, different]


async def test_run_that_already_stored_memories_stores_none_on_replay(
    session: AsyncSession, seeded: None
) -> None:
    maya = await customer_id(session, MAYA)
    run_id = await new_run(session, maya)

    assert await store_memories(maya, run_id, ["Customer works in the EU timezone"]) == 1
    assert await store_memories(maya, run_id, ["Customer is based in Europe"]) == 0
    assert len(await memories_of(session, MAYA)) == 1


async def test_memories_are_injected_into_a_later_ticket_for_the_same_customer(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    prompts_seen: list[str],
) -> None:
    await submit(client, f"How do I export my data? {PREFERENCE}")
    await work_once()
    assert prompts_seen == []

    run_id = await submit(client, "How do I export my data?")
    await work_once()

    assert prompts_seen
    assert all(f"- {PREFERENCE}" in prompt for prompt in prompts_seen)
    ticket = (await client.get(f"/api/runs/{run_id}")).json()["ticket_id"]
    detail = (await client.get(f"/api/tickets/{ticket}")).json()
    assert [m["role"] for m in detail["messages"]] == ["customer", "agent"]
    assert PREFERENCE not in " ".join(m["content"] for m in detail["messages"])


async def test_memories_never_leak_across_customers(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    prompts_seen: list[str],
) -> None:
    await submit(client, f"How do I export my data? {PREFERENCE}")
    await work_once()
    maya, daniel = await customer_id(session, MAYA), await customer_id(session, DANIEL)

    assert await relevant_memories(maya, "invoices by email") == [PREFERENCE]
    assert await relevant_memories(daniel, "invoices by email") == []
    await submit(client, "How do I export my data?", DANIEL)
    await work_once()

    assert prompts_seen == []
    assert await memories_of(session, DANIEL) == []


async def test_retrieval_returns_at_most_five_closest(session: AsyncSession, seeded: None) -> None:
    maya = await customer_id(session, MAYA)
    facts = [
        f"Customer uses integration number {word} daily"
        for word in ("alpha", "bravo", "carol", "delta", "echo", "foxtrot", "golf")
    ]
    facts.append("Customer prefers Slack notifications")
    for fact in facts:
        await store_memories(maya, await new_run(session, maya), [fact])

    found = await relevant_memories(maya, "Slack notifications")

    assert len(found) == 5
    assert found[0] == "Customer prefers Slack notifications"


async def test_extraction_failure_does_not_fail_the_run(
    client: AsyncClient,
    session: AsyncSession,
    seeded: None,
    work_once: WorkOnce,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def responder(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        if "Memories" in tools:
            raise RuntimeError("memory model is down")
        return keyword_responder(messages, tools)

    monkeypatch.setattr(
        "switchboard.agents.llm.FakeChatModel", lambda: FakeChatModel(responder=responder)
    )
    run_id = await submit(client, f"How do I export my data? {PREFERENCE}")
    await work_once()

    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert (run["status"], run["error"]) == ("succeeded", None)
    assert await memories_of(session, MAYA) == []
    ticket = (await client.get(f"/api/tickets/{run['ticket_id']}")).json()
    assert [m["role"] for m in ticket["messages"]] == ["customer", "agent"]


@pytest.mark.parametrize(
    "fact",
    [
        "Customer's card is 4242 4242 4242 4242",
        "My password is hunter2",
        "The API key is sk-abcdefghijklmnopqrstuvwx",
        "Contact them at maya@example.com",
        "Call +1 (415) 555-0100",
    ],
)
def test_sensitive_facts_are_dropped(fact: str) -> None:
    assert clean_facts([fact, "Customer prefers email"]) == ["Customer prefers email"]


def test_at_most_three_facts_are_kept() -> None:
    assert clean_facts(["a", "b", "c", "d", " ", "x" * 301]) == ["a", "b", "c"]


async def test_deleted_customer_gets_no_new_memories(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    run_id = await submit(client, f"How do I export my data? {PREFERENCE}")
    maya = (await session.scalars(select(Customer).where(Customer.email == MAYA))).one()
    await session.execute(
        Customer.__table__.update().where(Customer.id == maya.id).values(deleted_at=maya.created_at)
    )
    await session.commit()
    await work_once()

    assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "succeeded"
    assert (await session.scalars(select(CustomerMemory))).all() == []


async def test_account_deleted_in_a_run_does_not_get_its_memories_back(
    client: AsyncClient, session: AsyncSession, seeded: None, work_once: WorkOnce
) -> None:
    await submit(client, f"How do I export my data? {PREFERENCE}")
    await work_once()
    assert await memories_of(session, MAYA) == [PREFERENCE]

    await submit(client, f"Please delete my account. {TEAM}")
    await work_once()
    [approval] = (await client.get("/api/approvals", params={"status": "pending"})).json()
    await client.post(
        f"/api/approvals/{approval['id']}/decision", json={"approved": True, "reason": "ok"}
    )
    await work_once()

    assert (await session.scalars(select(CustomerMemory))).all() == []
