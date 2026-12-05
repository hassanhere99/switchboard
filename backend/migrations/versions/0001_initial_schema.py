"""Initial schema

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from switchboard.kb.embeddings import EMBEDDING_DIM

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

ACTIVE_RUN = "status IN ('queued', 'running', 'awaiting_approval')"


def uuid_pk() -> sa.Column[sa.Uuid]:
    return sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True)


def created_at() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def fk(column: str, target: str, nullable: bool = False) -> sa.Column[sa.Uuid]:
    return sa.Column(column, sa.Uuid(), sa.ForeignKey(target), nullable=nullable)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "customers",
        uuid_pk(),
        sa.Column("email", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("plan", sa.String(), nullable=False),
        created_at(),
        sa.CheckConstraint("plan IN ('free', 'pro', 'enterprise')", name="plan"),
    )

    op.create_table(
        "orders",
        uuid_pk(),
        fk("customer_id", "customers.id"),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("refunded_cents", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("currency", sa.String(), server_default="USD", nullable=False),
        sa.Column("status", sa.String(), server_default="paid", nullable=False),
        created_at(),
        sa.CheckConstraint("status IN ('paid', 'refunded', 'partially_refunded')", name="status"),
        sa.CheckConstraint("amount_cents > 0", name="amount_positive"),
        sa.CheckConstraint(
            "refunded_cents BETWEEN 0 AND amount_cents", name="refunded_within_amount"
        ),
    )
    op.create_index("ix_orders_customer_id", "orders", ["customer_id"])

    op.create_table(
        "refunds",
        uuid_pk(),
        fk("order_id", "orders.id"),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False, unique=True),
        created_at(),
        sa.CheckConstraint("amount_cents > 0", name="amount_positive"),
    )

    op.create_table(
        "tickets",
        uuid_pk(),
        fk("customer_id", "customers.id"),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="open", nullable=False),
        created_at(),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('open', 'awaiting_approval', 'escalated', 'resolved', 'failed')",
            name="status",
        ),
    )
    op.create_index("ix_tickets_customer_id", "tickets", ["customer_id"])

    op.create_table(
        "runs",
        uuid_pk(),
        fk("ticket_id", "tickets.id"),
        sa.Column("status", sa.String(), server_default="queued", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_by", sa.String()),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String()),
        sa.Column("input_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("cost_usd", sa.Numeric(10, 6), server_default=sa.text("0"), nullable=False),
        created_at(),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'awaiting_approval', 'succeeded', 'failed')",
            name="status",
        ),
    )
    op.create_index(
        "uq_runs_active_ticket",
        "runs",
        ["ticket_id"],
        unique=True,
        postgresql_where=sa.text(ACTIVE_RUN),
    )
    op.create_index("ix_runs_status_created_at", "runs", ["status", "created_at"])

    op.create_table(
        "messages",
        uuid_pk(),
        fk("ticket_id", "tickets.id"),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        fk("run_id", "runs.id", nullable=True),
        created_at(),
        sa.CheckConstraint("role IN ('customer', 'agent', 'system')", name="role"),
    )
    op.create_index("ix_messages_ticket_id_created_at", "messages", ["ticket_id", "created_at"])

    op.create_table(
        "run_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        fk("run_id", "runs.id"),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        created_at(),
    )
    op.create_index("ix_run_events_run_id_id", "run_events", ["run_id", "id"])

    op.create_table(
        "approvals",
        uuid_pk(),
        fk("run_id", "runs.id"),
        fk("ticket_id", "tickets.id"),
        sa.Column("tool_call_id", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(), server_default="pending", nullable=False),
        sa.Column("decision_reason", sa.String()),
        sa.Column("decided_by", sa.String()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        created_at(),
        sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name="status"),
        sa.UniqueConstraint("run_id", "tool_call_id", name="uq_approvals_run_id_tool_call_id"),
    )

    op.create_table(
        "tool_executions",
        sa.Column("idempotency_key", sa.String(), primary_key=True),
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column("args", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        created_at(),
    )

    op.create_table(
        "kb_chunks",
        uuid_pk(),
        sa.Column("doc_slug", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=False),
        sa.UniqueConstraint("doc_slug", "chunk_index", name="uq_kb_chunks_doc_slug_chunk_index"),
    )
    op.create_index(
        "ix_kb_chunks_embedding",
        "kb_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "customer_memories",
        uuid_pk(),
        fk("customer_id", "customers.id"),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=False),
        fk("source_run_id", "runs.id", nullable=True),
        created_at(),
    )
    op.create_index("ix_customer_memories_customer_id", "customer_memories", ["customer_id"])
    op.create_index(
        "ix_customer_memories_embedding",
        "customer_memories",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    for table in (
        "customer_memories",
        "kb_chunks",
        "tool_executions",
        "approvals",
        "run_events",
        "messages",
        "runs",
        "tickets",
        "refunds",
        "orders",
        "customers",
    ):
        op.drop_table(table)
    op.execute("DROP EXTENSION IF EXISTS vector")
