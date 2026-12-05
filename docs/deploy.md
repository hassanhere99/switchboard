# Deploying

One VM with Docker and the Compose plugin (v2.24 or newer). Caddy terminates TLS; everything else stays on the
internal Compose network. Point a DNS record for your domain at the VM and open ports 80 and 443.

## First deploy

```
git clone https://github.com/hassanhere99/switchboard && cd switchboard
cp .env.example .env
```

Edit `.env`:

| variable | value |
|---|---|
| `DOMAIN` | host name Caddy gets a certificate for, e.g. `support.example.com` |
| `API_KEYS` | one or more keys, comma-separated. Generate each with `openssl rand -hex 24` |
| `POSTGRES_PASSWORD` | database password. Set it before the first start; it is only read when the data volume is created |
| `LLM_PROVIDER=real`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `EMBEDDINGS_PROVIDER=openai` | to use real models; see `.env.example` |

`ALLOW_NO_AUTH` is forced to `false` by the production override. Compose refuses to start if `API_KEYS`,
`POSTGRES_PASSWORD` or `DOMAIN` is empty.

```
make prod-up
docker compose -f docker-compose.yml -f docker-compose.prod.yml run --rm api python -m switchboard.seed   # demo data, optional
```

Open `https://<DOMAIN>` and enter one of the keys. API clients send `Authorization: Bearer <key>`. Approvals record
who decided: the `X-Operator` header if sent, otherwise `key-<hash prefix>` of the key used.

## Upgrading

```
git pull
make prod-up
```

This rebuilds the images and recreates changed services. The `migrate` service runs `alembic upgrade head` first and
`api`/`worker` only start after it succeeds. Runs in progress when the worker stops are requeued by the reaper after
`RUN_TIMEOUT_S` (300 s by default). On `SIGTERM` the worker stops claiming and gets 40 s (`stop_grace_period`) to finish
in-flight runs.

## Keys

Rotate without overlap problems: set `API_KEYS=old,new` and run `make prod-up`, move clients and operators to the new
key, then set `API_KEYS=new` and run `make prod-up` again. Only `api` reads the variable. Anyone still using a removed
key gets a 401 and, in the console, the key prompt.

Keys are in the request URL for the event stream only (`?token=`). uvicorn runs without an access log and nginx logs the
path only. Caddy does not log requests unless you add a `log` directive to the `Caddyfile`; if you do, filter the
`token` query parameter.

## Backups

Postgres holds everything (tickets, approvals, memories, queue, checkpoints). Dump it nightly from the VM, e.g. in the
crontab of the user that owns the checkout:

```
0 3 * * * cd /srv/switchboard && docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres pg_dump -U switchboard -Fc switchboard > /var/backups/switchboard-$(date +\%F).dump
```

Copy the dumps off the machine and prune old ones. Restore into an empty database (stop the writers first):

```
docker compose -f docker-compose.yml -f docker-compose.prod.yml stop api worker
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres pg_restore -U switchboard -d switchboard --clean --if-exists < /var/backups/switchboard-2026-01-01.dump
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d
```

## Operations

```
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps
docker compose -f docker-compose.yml -f docker-compose.prod.yml logs -f worker api
```

Set `LOG_JSON=true` in `.env` for structured logs. The worker logs one `run finished` line per run with status,
duration, tokens and cost. `api` and `web` have healthchecks (`/api/healthz`); the worker has none and relies on
`restart: unless-stopped` plus the reaper. `GET /api/readyz` checks the database.
