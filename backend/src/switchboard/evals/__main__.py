"""Run the eval cases through the worker's own `process_run` against a freshly seeded database."""

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path

from alembic import command
from alembic.config import Config
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import func, select, text

from switchboard.agents.graph import Graph, build_graph
from switchboard.api.routes.approvals import decide
from switchboard.api.routes.tickets import create_ticket
from switchboard.api.schemas import Decision, TicketCreate
from switchboard.config import Settings, get_settings
from switchboard.db import get_engine, get_sessionmaker, psycopg_conninfo
from switchboard.evals.cases import Case, Outcome, check, load_cases
from switchboard.logging import configure_logging
from switchboard.models import Approval, Message, Run, RunEvent
from switchboard.seed import seed
from switchboard.worker.queue import claim_run
from switchboard.worker.run import process_run

DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://switchboard:switchboard@localhost:5432/switchboard_test"
)
WORKER_ID = "eval"
# A ticket needs one pass per pause on approvals plus the final one.
MAX_PASSES = 5
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


@dataclass
class Result:
    name: str
    passed: bool
    failures: list[str]
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int
    reply: str = field(repr=False)


async def reset_database(seed_dir: Path) -> None:
    async with get_sessionmaker()() as session:
        tables = (
            await session.execute(
                text(
                    "SELECT string_agg(format('%I', tablename), ', ') FROM pg_tables "
                    "WHERE schemaname = 'public' "
                    "AND tablename NOT IN ('alembic_version', 'checkpoint_migrations')"
                )
            )
        ).scalar_one()
        await session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await seed(session, seed_dir)


async def converse(graph: Graph, case: Case, message: str, decision: str | None) -> uuid.UUID:
    """Open a ticket with the message and work its run, deciding approvals as the case says."""
    async with get_sessionmaker()() as session:
        created = await create_ticket(
            TicketCreate(customer_email=case.customer_email, subject=case.name, message=message),
            session,
        )
    run_id = created.run.id
    for _ in range(MAX_PASSES):
        async with get_sessionmaker()() as session:
            run = await claim_run(session, WORKER_ID)
        if run is None:
            break
        await process_run(graph, run, WORKER_ID)
        async with get_sessionmaker()() as session:
            status = await session.scalar(select(Run.status).where(Run.id == run_id))
            if status != "awaiting_approval" or decision is None:
                break
            pending = await session.scalars(
                select(Approval.id).where(Approval.run_id == run_id, Approval.status == "pending")
            )
            for approval_id in pending.all():
                await decide(
                    approval_id,
                    Decision(approved=decision == "approve", reason=f"Eval: {decision}"),
                    session,
                    operator=WORKER_ID,
                )
    return run_id


async def collect_outcome(run_id: uuid.UUID) -> Outcome:
    async with get_sessionmaker()() as session:
        run = await session.get_one(Run, run_id)
        events = (
            await session.scalars(
                select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id)
            )
        ).all()
        reply = await session.scalar(
            select(Message.content)
            .where(Message.run_id == run_id, Message.role == "agent")
            .order_by(Message.created_at.desc())
            .limit(1)
        )
    return Outcome(
        run_status=run.status,
        routes=[e.payload["route"] for e in events if e.type == "agent.routed"],
        tools_called=[e.payload["tool"] for e in events if e.type == "tool.called"],
        approval_requested=any(e.type == "approval.requested" for e in events),
        reply=reply or "",
    )


async def run_case(graph: Graph, case: Case, seed_dir: Path) -> Result:
    await reset_database(seed_dir)
    started = time.monotonic()
    for message in case.earlier_messages:
        await converse(graph, case, message, None)
    run_id = await converse(graph, case, case.message, case.decision)
    latency_ms = round((time.monotonic() - started) * 1000)
    outcome = await collect_outcome(run_id)
    async with get_sessionmaker()() as session:
        totals = (
            await session.execute(
                select(
                    func.coalesce(func.sum(Run.input_tokens), 0),
                    func.coalesce(func.sum(Run.output_tokens), 0),
                    func.coalesce(func.sum(Run.cost_usd), Decimal(0)),
                )
            )
        ).one()
    failures = check(case.expect, outcome)
    return Result(
        name=case.name,
        passed=not failures,
        failures=failures,
        input_tokens=int(totals[0]),
        output_tokens=int(totals[1]),
        cost_usd=float(totals[2]),
        latency_ms=latency_ms,
        reply=outcome.reply,
    )


def print_table(results: list[Result]) -> None:
    width = max(len(r.name) for r in results)
    print(f"{'case':<{width}}  pass  {'tokens':>7}  {'cost':>9}  {'latency':>8}  failures")
    for r in results:
        print(
            f"{r.name:<{width}}  {'yes' if r.passed else 'NO':<4}  "
            f"{r.input_tokens + r.output_tokens:>7}  ${r.cost_usd:>8.4f}  "
            f"{r.latency_ms:>6}ms  {'; '.join(r.failures)}"
        )
    passed = sum(r.passed for r in results)
    print(f"\n{passed}/{len(results)} passed")


def missing_keys(settings: Settings) -> list[str]:
    models = [settings.supervisor_model, settings.specialist_model, settings.memory_model]
    if settings.llm_fallback_model:
        models.append(settings.llm_fallback_model)
    providers = {m.split(":", 1)[0] for m in models}
    if settings.embeddings_provider == "openai":
        providers.add("openai")
    return sorted(
        var
        for provider, var in KEY_VARS.items()
        if provider in providers and not getattr(settings, var.lower())
    )


def migrate(database_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")


async def run_all(cases: list[Case], seed_dir: Path) -> list[Result]:
    settings = get_settings()
    pool = AsyncConnectionPool(
        psycopg_conninfo(settings.database_url),
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=False,
    )
    await pool.open()
    try:
        checkpointer = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
        await checkpointer.setup()
        graph = build_graph(checkpointer)
        return [await run_case(graph, case, seed_dir) for case in cases]
    finally:
        await pool.close()
        await get_engine().dispose()


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m switchboard.evals")
    parser.add_argument("--live", action="store_true", help="use the real models (needs API keys)")
    parser.add_argument("--min-pass", type=float, help="required pass rate (default 1.0, live 0.8)")
    parser.add_argument("--only", action="append", default=[], help="run only this case")
    parser.add_argument("--cases", type=Path, default=Path("evals/cases.yaml"))
    parser.add_argument("--report", type=Path, default=Path("evals/report.json"))
    args = parser.parse_args()

    eval_url = os.environ.get("EVAL_DATABASE_URL") or os.environ.get(
        "TEST_DATABASE_URL", DEFAULT_DATABASE_URL
    )
    # The runner truncates every table, so it must never share a database with the app.
    if eval_url == get_settings().database_url:
        sys.exit("EVAL_DATABASE_URL is the app's DATABASE_URL; evals wipe their database")
    os.environ["DATABASE_URL"] = eval_url
    os.environ["LLM_PROVIDER"] = "real" if args.live else "fake"
    get_settings.cache_clear()
    settings = get_settings()
    configure_logging("WARNING", False)
    if args.live and (missing := missing_keys(settings)):
        sys.exit(f"--live needs API keys for the configured models; set {', '.join(missing)}")

    cases = load_cases(args.cases)
    if args.only:
        unknown = set(args.only) - {c.name for c in cases}
        if unknown:
            sys.exit(f"unknown case: {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c.name in args.only]
    min_pass = args.min_pass if args.min_pass is not None else (0.8 if args.live else 1.0)

    migrate(eval_url)
    results = asyncio.run(run_all(cases, Path("seed_data")))
    print_table(results)
    pass_rate = sum(r.passed for r in results) / len(results)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(
            {
                "mode": "live" if args.live else "fake",
                "pass_rate": pass_rate,
                "min_pass": min_pass,
                "cases": [asdict(r) for r in results],
            },
            indent=2,
        )
    )
    return 0 if pass_rate >= min_pass else 1


if __name__ == "__main__":
    sys.exit(main())
