FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
COPY alembic.ini ./
COPY migrations ./migrations
COPY seed_data ./seed_data
USER app
EXPOSE 8000
# No access log: it would record the `?token=` query string of the event stream. nginx logs requests.
CMD ["uvicorn", "switchboard.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
