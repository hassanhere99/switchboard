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
curl localhost:8000/api/customers   # pick an email
curl -X POST localhost:8000/api/tickets -H 'content-type: application/json' \
  -d '{"customer_email": "<email>", "subject": "Refunds", "message": "What is your refund policy?"}'
```

Open the console at http://localhost:8080 to create tickets, follow runs and approve or reject
pending actions (it proxies `/api` to the API). For frontend development run `npm run dev` in
`frontend/` (port 5173, proxies `/api` to localhost:8000).

The worker answers the ticket. Watch the run with `curl -N localhost:8000/api/runs/<run id>/events`
and read the reply with `curl localhost:8000/api/tickets/<ticket id>`.

## Development

Requires [uv](https://docs.astral.sh/uv/), Node 22 for the frontend, and a local Postgres with a `switchboard_test` database
(override with `TEST_DATABASE_URL`).

| command     | does |
|-------------|------|
| `make up` / `make down` / `make logs` | run the compose stack |
| `make migrate` / `make seed` | apply migrations / load demo customers, orders and knowledge base (idempotent) |
| `make test` | backend tests (pytest via uv) and frontend tests (Vitest) |
| `make lint` | ruff, ruff format check, mypy, ESLint and `tsc` for the frontend |
| `make fmt`  | apply ruff fixes and formatting |
