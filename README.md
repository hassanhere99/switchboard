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

The dev defaults run without authentication (`ALLOW_NO_AUTH=true`). To try auth, set `API_KEYS=<key>` in `.env`,
restart, and send `-H 'Authorization: Bearer <key>'`; the console asks for the key. The API refuses to start with
no keys unless `ALLOW_NO_AUTH=true`.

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
| `make prod-up` | start the production stack (see [docs/deploy.md](docs/deploy.md)) |
| `make eval` / `make eval-live` | run the eval cases against the fake / real models (see below) |
| `make lint` | ruff, ruff format check, mypy, ESLint and `tsc` for the frontend |
| `make fmt`  | apply ruff fixes and formatting |

## Evals

`backend/evals/cases.yaml` holds 15 tickets for the seeded customers with the routes, tools, approvals and reply
text each should produce. `make eval` runs them with the fake model, which has to pass all of them; CI does the same.
`make eval-live` runs them against the real models (needs `ANTHROPIC_API_KEY`, and `OPENAI_API_KEY` if configured;
passes at 80% by default). Each case starts from a truncated and re-seeded database, `EVAL_DATABASE_URL`
(default: the test database), so never point it at data you want to keep. Options: `--min-pass X`, `--only <case>`.
A report with tokens, cost and latency per case is written to `backend/evals/report.json`.

## Observability

The worker logs one `run finished` line per run (status, `duration_ms`, tokens, cost), and every line logged while
a run executes carries `run_id`, `ticket_id` and `attempt`. Set `LOG_JSON=true` for JSON output. The run panel in the
console shows tokens, cost and duration.

To trace runs in LangSmith, add this to `.env` (langchain reads it, no code change):

```
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=<key>
LANGSMITH_PROJECT=switchboard
```

## Deploying

[docs/deploy.md](docs/deploy.md) covers a single-VM deployment with TLS (Caddy), API keys, backups and upgrades.
