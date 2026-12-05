import uuid
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.models import Customer, Message, Run, Ticket


async def new_ticket(client: AsyncClient, email: str = "ada@example.com", **extra: Any) -> Any:
    body = {"customer_email": email, "subject": "Help", "message": "How do I reset my password?"}
    return await client.post("/api/tickets", json=body | extra)


async def test_list_customers(client: AsyncClient, seeded: None) -> None:
    response = await client.get("/api/customers")
    assert response.status_code == 200
    customers = response.json()
    assert len(customers) == 6
    assert {"id", "email", "name", "plan"} == set(customers[0])


async def test_create_ticket_queues_a_run_with_the_customer_message(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    response = await new_ticket(client, email)
    assert response.status_code == 201
    created = response.json()
    assert created["ticket"]["status"] == "open"
    assert created["run"]["status"] == "queued"
    message = (await session.scalars(select(Message))).one()
    assert (message.role, message.run_id) == ("customer", uuid.UUID(created["run"]["id"]))


async def test_create_ticket_unknown_customer_is_404(client: AsyncClient) -> None:
    response = await new_ticket(client, "nobody@example.com")
    assert response.status_code == 404
    assert response.json() == {"detail": "customer not found"}


async def test_create_ticket_validates_body(client: AsyncClient) -> None:
    response = await client.post("/api/tickets", json={"subject": "x"})
    assert response.status_code == 422


async def test_get_ticket_returns_messages_and_latest_run(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    created = (await new_ticket(client, email)).json()
    response = await client.get(f"/api/tickets/{created['ticket']['id']}")
    assert response.status_code == 200
    detail = response.json()
    assert [m["role"] for m in detail["messages"]] == ["customer"]
    assert detail["latest_run"]["id"] == created["run"]["id"]


async def test_get_unknown_ticket_and_run_are_404(client: AsyncClient) -> None:
    missing = uuid.uuid4()
    assert (await client.get(f"/api/tickets/{missing}")).status_code == 404
    assert (await client.get(f"/api/runs/{missing}")).status_code == 404
    assert (
        await client.post(f"/api/tickets/{missing}/messages", json={"content": "x"})
    ).status_code == 404


async def test_list_tickets_filters_and_paginates(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    ids = [(await new_ticket(client, email)).json()["ticket"]["id"] for _ in range(3)]
    await session.execute(
        update(Ticket).where(Ticket.id == uuid.UUID(ids[0])).values(status="resolved")
    )
    await session.commit()

    everything = (await client.get("/api/tickets")).json()
    assert [t["id"] for t in everything] == ids[::-1]
    resolved = (await client.get("/api/tickets", params={"status": "resolved"})).json()
    assert [t["id"] for t in resolved] == [ids[0]]

    page = (await client.get("/api/tickets", params={"limit": 1})).json()
    assert len(page) == 1
    older = (
        await client.get("/api/tickets", params={"before": page[0]["created_at"], "limit": 50})
    ).json()
    assert page[0]["id"] not in {t["id"] for t in older}
    assert (await client.get("/api/tickets", params={"limit": 0})).status_code == 422


async def test_message_on_ticket_with_active_run_is_409(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    ticket_id = (await new_ticket(client, email)).json()["ticket"]["id"]
    response = await client.post(f"/api/tickets/{ticket_id}/messages", json={"content": "again"})
    assert response.status_code == 409
    assert len((await session.scalars(select(Message))).all()) == 1


async def test_message_after_run_finished_queues_a_new_run_and_reopens_ticket(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    created = (await new_ticket(client, email)).json()
    ticket_id = uuid.UUID(created["ticket"]["id"])
    await session.execute(update(Run).values(status="succeeded"))
    await session.execute(update(Ticket).values(status="resolved"))
    await session.commit()

    response = await client.post(f"/api/tickets/{ticket_id}/messages", json={"content": "more"})
    assert response.status_code == 201
    body = response.json()
    assert body["run"]["id"] != created["run"]["id"]
    assert body["message"]["run_id"] == body["run"]["id"]
    assert (await client.get(f"/api/tickets/{ticket_id}")).json()["status"] == "open"


async def test_get_run_exposes_tokens_and_cost(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    run_id = (await new_ticket(client, email)).json()["run"]["id"]
    run = (await client.get(f"/api/runs/{run_id}")).json()
    assert (run["input_tokens"], run["output_tokens"], run["cost_usd"]) == (0, 0, 0)


async def test_text_fields_have_length_limits(
    client: AsyncClient, session: AsyncSession, seeded: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    assert (await new_ticket(client, email, subject="s" * 201)).status_code == 422
    assert (await new_ticket(client, email, message="m" * 5001)).status_code == 422
    at_limit = await new_ticket(client, email, subject="s" * 200, message="m" * 5000)
    assert at_limit.status_code == 201

    ticket_id = (await client.get("/api/tickets")).json()[0]["id"]
    too_long = await client.post(f"/api/tickets/{ticket_id}/messages", json={"content": "m" * 5001})
    assert too_long.status_code == 422
    approval = await client.post(
        f"/api/approvals/{uuid.uuid4()}/decision", json={"approved": True, "reason": "r" * 1001}
    )
    assert approval.status_code == 422
