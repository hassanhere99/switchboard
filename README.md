# switchboard

Multi-agent customer-support backend for a fictional SaaS ("Acme Cloud"). A supervisor routes each
ticket to a specialist agent (billing, account, knowledge). Agents use real tools against Postgres,
risky actions pause for human approval, and customers have long-term memory across tickets.
The app runs with no API keys (`LLM_PROVIDER=fake`). See [docs/architecture.md](docs/architecture.md).

## Quickstart

```
cp .env.example .env
make up
make seed
curl localhost:8000/api/readyz
```

## Development

Requires [uv](https://docs.astral.sh/uv/) and a local Postgres with a `switchboard_test` database
(override with `TEST_DATABASE_URL`).

| command     | does |
|-------------|------|
| `make up` / `make down` / `make logs` | run the compose stack |
| `make migrate` / `make seed` | apply migrations / load demo customers, orders and knowledge base (idempotent) |
| `make test` | backend tests (pytest via uv) |
| `make lint` | ruff, ruff format check, mypy |
| `make fmt`  | apply ruff fixes and formatting |
