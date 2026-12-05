# Working on switchboard

Read `docs/architecture.md` first. It is the source of truth; keep it in sync with the code in the same PR.

## Rules

- No over-engineering. No repository/service/manager layers, no abstract base classes with one implementation,
  no DI frameworks, no plugin systems, no "utils" dumping grounds. Plain functions and modules.
- No AI slop: no comments that restate the code, no emoji, no marketing language in docs or PR bodies,
  no placeholder/TODO code, no dead config. Docstrings only where the *why* is non-obvious.
- Type hints everywhere; `mypy --strict` passes on `backend/src`. `ruff check` and `ruff format --check` pass.
- Tests use a real Postgres (`TEST_DATABASE_URL`). Do not mock the database. LLMs in tests are always the fake model.
- Every PR keeps `docker compose up` working and the app runnable with no API keys.
- Keep diffs focused on the phase. Don't refactor earlier phases unless required; say so in the PR body if you do.

## Commands (from repo root)

- `make test` — backend tests  ·  `make lint` — ruff + mypy (+ frontend lint/typecheck once it exists)
- `make up` / `make down` — compose stack  ·  `make migrate` · `make seed`

## Local dev without Docker (used by agents in a sandbox)

Postgres 16 + pgvector runs at `postgresql://switchboard:switchboard@localhost:5432/switchboard`
(test DB: `switchboard_test`). In code use the `postgresql+psycopg://` scheme for SQLAlchemy.
Avoid Postgres-17-only features. Docker Hub is not reachable in the sandbox; write Dockerfiles/compose carefully,
validate with `docker compose config`, and rely on CI to build images.

## Git / PRs

- Branch per phase, stacked: each phase branch is based on the previous phase branch.
- Commit messages: imperative subject ≤ 72 chars, body explains why. End every commit message with:

  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_01CP6b2dzPfE1TxuiahPFJjS
  ```
- PR body sections: **What**, **Why**, **How to test**, **Reviewer notes** (decisions, tradeoffs, anything surprising).
  End PR body with:

  ```
  🤖 Generated with [Claude Code](https://claude.com/claude-code)

  https://claude.ai/code/session_01CP6b2dzPfE1TxuiahPFJjS
  ```
