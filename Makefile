TEST_DATABASE_URL ?= postgresql+psycopg://switchboard:switchboard@localhost:5432/switchboard_test
export TEST_DATABASE_URL

.PHONY: up down prod-up logs migrate seed test eval eval-live lint fmt

up:
	docker compose up --build -d

prod-up:
	docker compose -f docker-compose.yml -f docker-compose.prod.yml up --build -d

down:
	docker compose down

logs:
	docker compose logs -f

migrate:
	docker compose run --rm migrate

seed:
	docker compose run --rm api python -m switchboard.seed

test:
	cd backend && uv run pytest
	cd frontend && npm test

eval:
	cd backend && uv run python -m switchboard.evals

eval-live:
	cd backend && uv run python -m switchboard.evals --live

lint:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy
	cd frontend && npm run lint && npm run typecheck

fmt:
	cd backend && uv run ruff check --fix . && uv run ruff format .
