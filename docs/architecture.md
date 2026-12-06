# Switchboard — Architecture

Multi-agent customer-support backend for a fictional SaaS ("Acme Cloud").
A **supervisor** routes each ticket to a **specialist agent** (billing, account, knowledge).
Agents use real tools against real tables. Risky actions **pause for human approval**
and resume exactly once. Customers have **long-term memory** across tickets.

This document is the source of truth. If code disagrees with it, fix one of them in the same PR.

## Principles

- Boring, few moving parts. Postgres is the only stateful service (data, job queue, vectors, LangGraph checkpoints).
- Everything runs with `docker compose up`. The app runs with **no API keys** (`LLM_PROVIDER=fake`).
- Side-effecting tools are idempotent. Resuming a graph re-executes the interrupted node; that must never double-refund.
- Tests hit a real Postgres. No mocking the database.

## Services (docker-compose.yml)

| service  | image / build                      | role |
|----------|------------------------------------|------|
| postgres | `pgvector/pgvector:pg17`           | data, queue, vectors, checkpoints |
| migrate  | backend image, `alembic upgrade head` then exits | schema |
| api      | backend image, `uvicorn switchboard.api.app:app` | HTTP + SSE |
| worker   | backend image, `python -m switchboard.worker`    | claims runs, executes graphs |
| web      | frontend image (node build → nginx) | SPA; nginx proxies `/api/*` → `api:8000` |

`api` and `worker` share one image. `api`/`worker` depend on `migrate` completing successfully.

`docker-compose.prod.yml` (used with `make prod-up`, see `docs/deploy.md`) overrides the stack for a single VM: no published ports except a
`caddy` service (`caddy:2-alpine`, TLS for `DOMAIN`, reverse proxy to `web:80`, `Caddyfile`), `restart: unless-stopped`, memory limits, healthchecks for
`api` (`/api/healthz`) and `web`, and required `API_KEYS`, `POSTGRES_PASSWORD` and `DOMAIN`. The worker has no healthcheck: Compose restarts it when it
exits and the reaper requeues the runs a dead worker held.

## Repository layout

```
backend/
  pyproject.toml, uv.lock, Dockerfile, alembic.ini
  migrations/
  src/switchboard/
    config.py          # pydantic-settings Settings, get_settings()
    db.py              # async engine, session factory
    models.py          # SQLAlchemy ORM models
    events.py          # emit_event(run_id, type, payload)
    api/               # app.py, deps.py (sessions, API key auth), schemas.py, routes/*.py
    worker/            # __main__.py (startup, loops), queue.py (claim/finish/reap), run.py (process_run)
    agents/            # llm.py, fake.py, state.py, graph.py, supervisor.py, specialists.py, prompts.py
    tools/             # billing.py, account.py, kb.py, policy.py, idempotency.py
    memory/            # extract.py, retrieve.py
    kb/                # embeddings.py, ingest.py
    seed.py            # python -m switchboard.seed
  seed_data/           # customers.json, orders.json, kb/*.md
  tests/
  src/switchboard/evals/  # case schema + matching, runner (python -m switchboard.evals)
  evals/               # cases.yaml
frontend/              # Vite + React + TS
docker-compose.yml, docker-compose.prod.yml, Caddyfile, .env.example, Makefile, .github/workflows/ci.yml
docs/architecture.md, docs/deploy.md
```

## Tech choices (pin in lockfiles)

Python 3.12, uv, FastAPI, SQLAlchemy 2 (async) + psycopg 3, Alembic, pydantic-settings,
langgraph 1.x + langgraph-checkpoint-postgres (`AsyncPostgresSaver`), langchain 1.x
(`init_chat_model`), langchain-openai, langchain-anthropic, pgvector (python), structlog,
sse-starlette, pytest + pytest-asyncio + httpx. Ruff (lint+format), mypy (strict on `src/`).
Frontend: Vite, React 19, TypeScript strict, react-router, TanStack Query, plain CSS. Vitest.

## Data model

All ids are UUID (`gen_random_uuid()`) except `run_events.id` (bigserial). Timestamps are `timestamptz`.
Status columns are `text` + CHECK constraint (not PG enums — easier migrations).

- `customers(id, email UNIQUE, name, plan ['free','pro','enterprise'], created_at, deleted_at NULL)`
- `orders(id, customer_id FK, amount_cents int, refunded_cents int default 0, currency, status ['paid','refunded','partially_refunded'], created_at)`
- `refunds(id, order_id FK, amount_cents, reason, idempotency_key UNIQUE, created_at)`
- `tickets(id, customer_id FK, subject, status ['open','awaiting_approval','escalated','resolved','failed'], created_at, updated_at)`
- `messages(id, ticket_id FK, role ['customer','agent','system'], content, run_id FK NULL, created_at)`
- `runs(id, ticket_id FK, status ['queued','running','awaiting_approval','succeeded','failed'], attempts int, locked_by text NULL, locked_at NULL, error text NULL, input_tokens int, output_tokens int, cost_usd numeric(10,6), created_at, started_at, finished_at)`
  - partial UNIQUE index on `(ticket_id) WHERE status IN ('queued','running','awaiting_approval')` → one active run per ticket.
  - index on `(status, created_at)`.
- `run_events(id bigserial, run_id FK, type text, payload jsonb, created_at)`; index `(run_id, id)`.
- `approvals(id, run_id FK, ticket_id FK, tool_call_id text, action text, payload jsonb, status ['pending','approved','rejected'], decision_reason, decided_by, decided_at, created_at)`; UNIQUE `(run_id, tool_call_id)`.
- `tool_executions(idempotency_key text PK, tool text, args jsonb, result jsonb, created_at)`
- `kb_chunks(id, doc_slug, title, chunk_index, content, embedding vector(EMBEDDING_DIM))`; UNIQUE `(doc_slug, chunk_index)`; HNSW index `vector_cosine_ops`.
- `customer_memories(id, customer_id FK, content, embedding vector(EMBEDDING_DIM), source_run_id FK NULL, created_at)`; HNSW index.
- LangGraph checkpoint tables: created by `AsyncPostgresSaver.setup()` at worker start (not Alembic; Alembic's `include_object` ignores them).

`EMBEDDING_DIM` = 1536, defined once in `kb/embeddings.py` and imported by the models and the migration (OpenAI `text-embedding-3-small`; the fake embedder also emits 1536).

## Job queue (the `runs` table)

A **run** = one processing pass of a ticket by the graph. LangGraph `thread_id = str(ticket_id)`,
so a ticket's conversation state persists across runs.

Claim (worker), one statement:
```sql
UPDATE runs SET status='running', locked_by=:worker, locked_at=now(),
       attempts=attempts+1, started_at=coalesce(started_at, now())
WHERE id = (SELECT id FROM runs WHERE status='queued'
            ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
RETURNING *;
```
- Idle → sleep `WORKER_POLL_INTERVAL` (default 1s). Concurrency: `WORKER_CONCURRENCY` asyncio tasks (default 4).
- Reaper (every 30s): `running` with `locked_at < now() - (RUN_TIMEOUT_S + REAP_GRACE_S)` → back to `queued` if `attempts < MAX_ATTEMPTS` (3) else `failed`.
- Graph raised → `failed`, `error` set, ticket `failed`, event `run.failed`. Approvals still `pending` on a failed run (also when the reaper fails it) become `rejected` by `system` with reason "Run failed". A later message starts a fresh run; LangGraph drops the interrupted step and does not resume it.
- Graph interrupted (checked on the graph state after every invocation) → run `awaiting_approval`, ticket `awaiting_approval`, `attempts` reset to 0. Fenced like finishing a run. If no approval of the run is pending any more by then (an operator was faster than the worker), the run goes straight back to `queued`.
- Graph finished → run `succeeded`, ticket `resolved` (or `escalated` if the escalate tool ran).
- Approval decision → in the same transaction, once the run has no pending approval left (the run row is locked to order concurrent decisions), the run goes back to `queued` and the ticket to `open`. A worker that claims it finds the interrupt in the checkpoint and resumes with `Command(resume={"approved", "reason"})` (a map of interrupt id → decision when the graph has several), emitting `run.resumed` instead of `run.started`. A claimed run whose interrupt still has an undecided approval is parked again without invoking the graph.
- SIGTERM: stop claiming, finish in-flight runs (bounded by `SHUTDOWN_GRACE_S`), exit.
- Each graph invocation is wrapped in `asyncio.wait_for(RUN_TIMEOUT_S)`; a timeout fails the run. Finishing a run is fenced on `status='running' AND locked_by=:worker`, so a run the reaper took back is not overwritten. `locked_at` is not refreshed after the claim, so the invariant is that a live run finishes (start event, input, graph, finish) within `RUN_TIMEOUT_S + REAP_GRACE_S` (default 60 s grace, covering everything but the graph); otherwise the reaper requeues it and a second worker runs it concurrently.
- Graph input for a run = the customer messages with `messages.run_id = run.id` (the API creates the message together with its run). Their ids are used as LangGraph message ids, so a retried run does not duplicate them.
- A reclaimed run looks at the thread's checkpoint first: if it belongs to this run and has pending nodes, the worker continues it (`ainvoke(None)`); if the graph already finished, it only closes the run. A fresh input is sent only when the checkpoint is from an earlier run.

## Events

`emit_event(run_id, type, payload)` inserts into `run_events` in its own short transaction.
Types: `run.started`, `run.resumed`, `agent.routed {route, reason}`, `tool.called {tool, args, tool_call_id}` (once per call, not again when a paused tool node re-runs),
`tool.result {tool, tool_call_id, ok, summary}`, `approval.requested {approval_id, action, payload}`,
`approval.decided {approval_id, approved, reason}`, `message.created {message_id, role}`,
`run.completed {status}`, `run.failed {error}`.

SSE endpoint polls `run_events WHERE run_id=? AND id > last_id` every 500ms, honours `Last-Event-ID`,
sends `id:` = event id and `data` = `{type, payload, created_at}` (no SSE `event:` name), closes after a terminal event (`run.completed`/`run.failed`) or when the run is
`awaiting_approval` (client reconnects after decision). No LISTEN/NOTIFY, no Redis.

## HTTP API (prefix `/api`)

| method | path | notes |
|---|---|---|
| GET | `/healthz` | liveness, no DB |
| GET | `/readyz` | `SELECT 1` |
| POST | `/tickets` | `{customer_email, subject, message}` → 201 `{ticket, run}`; 404 unknown customer |
| GET | `/tickets` | `?status=&limit=50&before=<created_at cursor>` |
| GET | `/tickets/{id}` | ticket + messages + latest run |
| POST | `/tickets/{id}/messages` | `{content}` → 201 `{message, run}`; 409 if active run |
| GET | `/runs/{id}` | run incl. tokens/cost |
| GET | `/runs/{id}/events` | SSE |
| GET | `/approvals` | `?status=pending` |
| POST | `/approvals/{id}/decision` | `{approved: bool, reason: str}` → 200; 404 unknown, 409 if already decided. `decided_by` is the `X-Operator` header, else a label of the key used (see Auth) |
| GET | `/customers` | list (for the demo UI's "new ticket" form) |

Errors: `{"detail": "..."}` with correct status codes. Pydantic schemas in `api/schemas.py`, never return ORM objects.

### Auth and limits

- Every route except `/healthz` and `/readyz` requires `Authorization: Bearer <key>`, checked with `hmac.compare_digest` against each key in `API_KEYS`
  (comma-separated, so a new key can be added before the old one is removed). Missing or wrong key → 401 with `WWW-Authenticate: Bearer`.
  The dependency is applied per router in `create_app`, so a route added to an included router is protected without further code.
- `GET /runs/{id}/events` also accepts `?token=<key>`, because `EventSource` cannot set headers. No other route does. Because the key is in the URL there,
  uvicorn runs with `--no-access-log` and nginx logs `$uri` (no query string). Do not add a proxy that logs full URLs for this route.
- The app refuses to start (lifespan check) when `API_KEYS` is empty unless `ALLOW_NO_AUTH=true`; with that flag and no keys the API is open. Dev defaults
  (`.env.example`, `docker-compose.yml`) allow it; the prod override forces it off and requires `API_KEYS`.
- Approvals: `decided_by` is the `X-Operator` header when sent, else `key-<first 8 hex of sha256(key)>`, else `operator` when auth is off.
- The frontend asks for a key when the API answers 401 and keeps it in `sessionStorage` (tab-scoped, "Sign out" clears it). It sends it as the bearer
  header and as `?token=` on the event stream.
- CORS: `CORS_ORIGINS` (comma-separated). Empty adds no CORS middleware; the console is served same-origin through nginx.
- Input limits: ticket `subject` 200, ticket `message` and message `content` 5000, approval `reason` 1000 characters (422 beyond that); nginx
  `client_max_body_size 64k`.

## LLMs

`agents/llm.py`:
- `get_chat_model(role)` where role ∈ `supervisor|specialist|memory`. Model string per role from settings,
  format `provider:model` (e.g. `anthropic:claude-haiku-5-5` for supervisor/memory, `anthropic:claude-sonnet-5-5` for specialists, an `openai:` model as fallback) via `init_chat_model`.
- `LLM_FALLBACK_MODEL` optional → `.with_fallbacks([...])`.
- `LLM_PROVIDER=fake` → `agents/fake.py` `FakeChatModel(BaseChatModel)`: supports `bind_tools` and
  `with_structured_output`; deterministic, keyword rules over the last customer message
  (e.g. "refund" → billing route → `list_orders` then `issue_refund`). Tests can pass a scripted responder.
  The fake is a first-class dev/test mode, not a stub.
- `LLM_TIMEOUT_S` and `LLM_MAX_RETRIES` are passed to `init_chat_model` for every model, fallback included (tested for Anthropic and OpenAI).
- Token usage is collected per run with `UsageMetadataCallbackHandler` (from `AIMessage.usage_metadata`, keyed by model name); cost from a small price table in `config.py` matched by model-name prefix (unknown models cost 0 and log a warning); added onto `runs`.

Embeddings (`kb/embeddings.py`): `EMBEDDINGS_PROVIDER=openai|fake`. Fake = deterministic hashed bag-of-words (stopwords skipped) → 1536-d, L2-normalised (so similar text retrieves similar chunks in tests).

## Graph (`agents/graph.py`)

State (`agents/state.py`, TypedDict): `messages` (add_messages), `ticket_id`, `customer_id`, `run_id`,
`profile: str`, `memories: list[str]`, `route: str | None`, `hops: int`, `escalated: bool`.
`route` and `hops` are per-run: the worker resets them in the graph input of every run. The ticket's `escalated` status is set by the tool in the DB, so the state has no `escalated` field yet.

```
START → load_context → supervisor ─┬─ billing   ─┐
                                    ├─ account   ─┼→ supervisor (max MAX_HOPS=3) 
                                    ├─ knowledge ─┘
                                    └─ respond → extract_memories → END
```
- `load_context`: customer profile (one line in `profile`) + top-5 memories by similarity to the latest customer message (phase 6; empty before).
- `supervisor`: `with_structured_output(Route{route: Literal['billing','account','knowledge','respond'], reason})`. Emits `agent.routed`. Increments `hops` on every pass and forces `respond` (without a model call) when `hops >= MAX_HOPS`. Control returns to it after each specialist, which normally picks `respond`. The fake supervisor routes to a specialist only if nobody has answered the latest customer message yet.
- Specialists: each is a small ReAct loop (model.bind_tools ↔ ToolNode) compiled as a subgraph with its own tool set and system prompt. Max 6 tool iterations.
- `supervisor` and `respond` end their model input with a human turn: when the conversation's last message is not from a human (a specialist's answer), a transient `HumanMessage` instruction is appended to what the model sees, because current Anthropic models reject a conversation that ends with an assistant message. It is never written to the state.
- `respond`: one `specialist`-role model call (no tools) writes the customer-facing reply from the conversation; it is added to `messages`, stored in the `messages` table (role `agent`, once per run) and announced with `message.created`.
- `extract_memories` (phase 6).
- Checkpointer: `AsyncPostgresSaver`, `thread_id=str(ticket_id)`.

Tools get `run_id`, `customer_id`, `tool_call_id` via `InjectedState` / `InjectedToolCallId` — never from the LLM. A customer can only touch their own orders.

| tool | agent | side effect | approval |
|---|---|---|---|
| `get_customer_profile` | all | no | no |
| `list_orders(order_id?)` | billing | no | no |
| `issue_refund(order_id, amount_cents, reason)` | billing | yes | if `amount_cents > AUTO_REFUND_LIMIT_CENTS` (5000) |
| `update_email(new_email)` | account | yes | no |
| `delete_account(reason)` | account | yes | always |
| `search_kb(query)` | knowledge | no | no |
| `escalate_to_human(reason)` | all | sets ticket `escalated` | no |

## Human approval + idempotency (`tools/policy.py`, `tools/idempotency.py`)

Inside a side-effecting tool, in this order:
1. Validate (ownership, order placed ≤ 30 days ago, amount ≤ refundable). Invalid → return an error string to the LLM (not an exception).
2. If policy requires approval: upsert `approvals` row keyed `(run_id, tool_call_id)` (ON CONFLICT DO NOTHING),
   emit `approval.requested` (only when newly inserted), then `decision = interrupt({"approval_id": ...})`.
   On resume `decision = {"approved": bool, "reason": str}`. Rejected → return "Rejected by operator: …".
3. Execute through `run_idempotent(key=f"{run_id}:{tool_call_id}", tool, args, effect)`: in one transaction, claim the key with
   `INSERT INTO tool_executions ... ON CONFLICT DO NOTHING` (`SELECT ... FOR UPDATE` cannot lock a row that does not exist yet).
   A concurrent caller blocks on that insert until the first transaction ends, then returns its stored result. If the key was claimed,
   the effect runs on the same session and the result is stored; effect and record commit atomically.

`tool_call_id` is stable across resume because the AIMessage containing it is checkpointed.
Resuming re-executes the whole tool node. Because the effect may already have committed (a crash after it), the tool first
returns the stored result when its key is recorded, instead of validating again against state the effect has changed.
After `interrupt` returns, the tool reads the decision from its `approvals` row, not from the resume value: LangGraph matches
resume values to `interrupt()` calls by call order, which does not follow tool calls when one AI message makes several.
Test this explicitly: approve → resume → kill/resume again → exactly one `refunds` row.

Several gated calls in one AI message: the tool node runs them concurrently, each creates its approval row (and `approval.requested`),
and LangGraph surfaces a single interrupt for the node. The run is requeued only when every approval of the run is decided, then
resumed once; each call proceeds or is rejected on its own approval. An approval is never resumed half-decided.

`issue_refund` locks the order row (`FOR UPDATE`) in the effect and checks the refundable amount again, so concurrent refunds of one
order cannot exceed it, whatever the approvals said earlier. `delete_account` is a soft delete: `customers.deleted_at` is set, the email
becomes `deleted-<id>@deleted.invalid` and the name `Deleted customer`, and the customer's memories are deleted. Tickets, messages, orders
and refunds stay for audit. Deleted customers are hidden from `GET /customers` and cannot open tickets or add messages (404/409).

## Memory (phase 6)

`load_context` embeds the customer's latest message and loads the top 5 closest `customer_memories` of that customer only
(`WHERE customer_id = ...`). They go into the system prompt of the specialists and `respond` as a "Notes from earlier tickets"
section; they are state, never conversation messages.

After `respond`, `extract_memories` sends this run's exchange to the `memory` model (`with_structured_output`) for at most 3 durable
facts (preferences, team/plan context, recurring issues; not one-off ticket details). The prompt forbids secrets and personal data
and a regex drops facts that contain card/phone-like digit runs, email addresses, passwords or API keys. A fact is skipped when its
cosine similarity to an existing memory of the customer is > 0.9 (`<=>` distance < 0.1). Otherwise it is stored with its
embedding and `source_run_id`. A run that already stored memories stores none on a replay.

Extraction failures are logged and never fail the run. The insert holds a share lock on the customer row and checks `deleted_at`, so
a deleted customer gets no memories, including when `delete_account` ran earlier in the same run.

## Evals

`backend/evals/cases.yaml`: 15 cases, validated by the `Case` model in `evals/cases.py`:
`{name, customer_email, message, earlier_messages, decision, expect: {routes, tools_called, approval_required, reply_contains, reply_not_contains}}`.
Customers and orders are the seeded ones. `routes` and `tools_called` are subset matches, `reply_*` are case-insensitive substring checks, and a run that
does not end `succeeded` always fails. `earlier_messages` are answered first, each as its own ticket, so memories reach the case's ticket.
`decision` (`approve|reject`) is required exactly when `approval_required` is true: the runner decides the approval through the approvals route and the
reply is checked after the resume.

`python -m switchboard.evals [--live] [--min-pass X] [--only name]` migrates the database in `EVAL_DATABASE_URL` (default `TEST_DATABASE_URL`, then
`switchboard_test`), and per case truncates every table and re-seeds. It refuses to run if that is the app's `DATABASE_URL`. Tickets are created with the API's route
functions and runs are claimed and executed with the worker's `claim_run` and `process_run`, so evals exercise what production runs. It prints a table
(pass, failures, tokens, cost, latency), writes `evals/report.json` (gitignored), and exits 1 if the pass rate is below `--min-pass` (default 1.0, 0.8 with `--live`).
`--live` sets `LLM_PROVIDER=real` and exits early when a key for a configured model is missing. Fake mode must pass every case: when it does not, the
fake responder is improved, never the expectation. CI runs fake mode after the tests. `make eval`, `make eval-live`.

## Observability

`process_run` binds `run_id`, `ticket_id` and `attempt` into structlog's contextvars for the whole pass, so every log line written while the graph runs, tools
included, carries them. A run that finishes logs one `run finished` line with `status`, `owned`, `duration_ms` (processing time of that pass, not time
spent waiting for an operator), and the run's total `input_tokens`, `output_tokens` and `cost_usd`. The run panel in the UI shows the same tokens and
cost, plus the duration between `started_at` and `finished_at`, from `GET /runs/{id}` and the ticket's `latest_run`.

Tracing with LangSmith is optional and needs no code: langchain reads `LANGSMITH_TRACING`, `LANGSMITH_API_KEY` and `LANGSMITH_PROJECT` from the environment.

## Config (env, see `.env.example`)

`DATABASE_URL`, `LLM_PROVIDER` (fake|real), `SUPERVISOR_MODEL`, `SPECIALIST_MODEL`, `MEMORY_MODEL`, `LLM_FALLBACK_MODEL`,
`LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `EMBEDDINGS_PROVIDER`,
`AUTO_REFUND_LIMIT_CENTS`, `MAX_HOPS`, `WORKER_CONCURRENCY`, `WORKER_POLL_INTERVAL`, `RUN_TIMEOUT_S`, `REAP_GRACE_S`, `MAX_ATTEMPTS`, `SHUTDOWN_GRACE_S`,
`API_KEYS`, `ALLOW_NO_AUTH`, `CORS_ORIGINS`, `LOG_LEVEL`, `LOG_JSON`. Evals only: `EVAL_DATABASE_URL`. Production compose only: `DOMAIN`, `POSTGRES_PASSWORD`.
