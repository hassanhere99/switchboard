TEST_DATABASE_URL ?= postgresql+psycopg://switchboard:switchboard@localhost:5432/switchboard_test
export TEST_DATABASE_URL

.PHONY: up down logs test lint fmt

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f

test:
	cd backend && uv run pytest

lint:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy

fmt:
	cd backend && uv run ruff check --fix . && uv run ruff format .
