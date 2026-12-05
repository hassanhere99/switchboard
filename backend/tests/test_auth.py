import uuid
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.api.app import create_app
from switchboard.api.deps import key_label
from switchboard.config import get_settings
from switchboard.models import Approval, Customer

KEY = "k-current"
OLD_KEY = "k-previous"
HEALTH_PATHS = {"/api/healthz", "/api/readyz"}

# Read from the real app's OpenAPI document, so a route added later is covered without touching
# this file.
PROTECTED = [
    (method.upper(), path)
    for path, operations in create_app().openapi()["paths"].items()
    if path not in HEALTH_PATHS
    for method in operations
]


def set_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    set_settings(monkeypatch, API_KEYS=f"{KEY},{OLD_KEY}")
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def url(path: str) -> str:
    return path.replace("{run_id}", str(uuid.uuid4())).replace("{approval_id}", str(uuid.uuid4()))


def test_every_protected_route_was_found() -> None:
    assert len(PROTECTED) >= 8


@pytest.mark.parametrize(("method", "path"), PROTECTED)
@pytest.mark.parametrize("headers", [{}, bearer("wrong"), {"Authorization": f"Basic {KEY}"}])
async def test_protected_routes_reject_missing_or_wrong_key(
    client: AsyncClient, keys: None, method: str, path: str, headers: dict[str, str]
) -> None:
    response = await client.request(method, url(path), headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(("method", "path"), PROTECTED)
async def test_protected_routes_reject_a_query_token_except_on_the_stream(
    client: AsyncClient, keys: None, method: str, path: str
) -> None:
    response = await client.request(method, url(path), params={"token": KEY})
    assert response.status_code == (404 if path.endswith("/events") else 401)


@pytest.mark.parametrize("path", sorted(HEALTH_PATHS))
async def test_health_needs_no_key(client: AsyncClient, keys: None, path: str) -> None:
    assert (await client.get(path)).status_code == 200


@pytest.mark.parametrize("key", [KEY, OLD_KEY])
async def test_any_configured_key_is_accepted(client: AsyncClient, keys: None, key: str) -> None:
    response = await client.get("/api/customers", headers=bearer(key))
    assert response.status_code == 200


async def test_stream_accepts_a_token_query_parameter(client: AsyncClient, keys: None) -> None:
    events = f"/api/runs/{uuid.uuid4()}/events"
    # Authenticated but the run does not exist: 404, not 401.
    assert (await client.get(events, params={"token": KEY})).status_code == 404
    assert (await client.get(events, headers=bearer(KEY))).status_code == 404
    assert (await client.get(events, params={"token": "wrong"})).status_code == 401


async def test_decided_by_defaults_to_the_key_label_and_x_operator_overrides_it(
    client: AsyncClient, session: AsyncSession, seeded: None, keys: None
) -> None:
    email = (await session.scalars(select(Customer.email).limit(1))).one()
    body = {"customer_email": email, "subject": "s", "message": "m"}
    created = (await client.post("/api/tickets", json=body, headers=bearer(KEY))).json()
    for tool_call_id in ("a", "b"):
        session.add(
            Approval(
                run_id=uuid.UUID(created["run"]["id"]),
                ticket_id=uuid.UUID(created["ticket"]["id"]),
                tool_call_id=tool_call_id,
                action="issue_refund",
                payload={},
            )
        )
    await session.commit()
    first, second = (await client.get("/api/approvals", headers=bearer(KEY))).json()

    decision = {"approved": False, "reason": "no"}
    by_key = await client.post(
        f"/api/approvals/{first['id']}/decision", json=decision, headers=bearer(OLD_KEY)
    )
    named = await client.post(
        f"/api/approvals/{second['id']}/decision",
        json=decision,
        headers=bearer(KEY) | {"X-Operator": "dana"},
    )
    assert by_key.json()["decided_by"] == key_label(OLD_KEY)
    assert key_label(OLD_KEY) != key_label(KEY)
    assert OLD_KEY not in key_label(OLD_KEY)
    assert named.json()["decided_by"] == "dana"


async def test_no_keys_with_allow_no_auth_leaves_the_api_open(client: AsyncClient) -> None:
    assert get_settings().api_key_list == []
    assert (await client.get("/api/customers")).status_code == 200


async def test_startup_refuses_without_keys_unless_no_auth_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_settings(monkeypatch, ALLOW_NO_AUTH="false")
    try:
        app = create_app()
        with pytest.raises(RuntimeError, match="API_KEYS"):
            async with app.router.lifespan_context(app):
                pass

        set_settings(monkeypatch, API_KEYS=KEY)
        async with app.router.lifespan_context(app):
            pass

        set_settings(monkeypatch, API_KEYS="", ALLOW_NO_AUTH="true")
        async with app.router.lifespan_context(app):
            pass
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def preflight(app: FastAPI) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.options(
            "/api/customers",
            headers={"Origin": "https://ui.example", "Access-Control-Request-Method": "GET"},
        )


async def test_cors_is_off_unless_origins_are_configured(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "access-control-allow-origin" not in (await preflight(app)).headers
    set_settings(monkeypatch, CORS_ORIGINS="https://ui.example, https://other.example")
    try:
        response = await preflight(create_app())
        assert response.headers["access-control-allow-origin"] == "https://ui.example"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
