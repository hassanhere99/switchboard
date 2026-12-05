import re
import uuid
from typing import Any

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field
from sqlalchemy import select

from switchboard.agents import prompts
from switchboard.agents.llm import get_chat_model
from switchboard.agents.state import GraphState
from switchboard.db import get_sessionmaker
from switchboard.kb.embeddings import embed_texts
from switchboard.models import Customer, CustomerMemory, Message

log = structlog.get_logger()

MAX_FACTS = 3
MAX_FACT_CHARS = 300
# Cosine similarity above 0.9 is a distance below 0.1.
DUPLICATE_DISTANCE = 0.1

# The prompt tells the model not to record these; this catches it when it does anyway.
SENSITIVE = re.compile(
    r"\d(?:[\s().-]{0,2}\d){8,}"  # card, bank and phone numbers
    r"|[^@\s]+@[^@\s]+\.[^@\s]+"  # email addresses
    r"|\b(?:pass(?:word|code|wd)|cvv|ssn|social security|secret|private key|bearer)\b"
    r"|\bapi[\s_-]?key\b"
    r"|\b(?:sk|pk|ghp|xox[bp])[_-][A-Za-z0-9_-]{16,}",
    re.IGNORECASE,
)


class Memories(BaseModel):
    facts: list[str] = Field(description=f"At most {MAX_FACTS} durable facts about the customer")


def clean_facts(facts: list[str]) -> list[str]:
    cleaned = (fact.strip() for fact in facts)
    return [f for f in cleaned if f and len(f) <= MAX_FACT_CHARS and not SENSITIVE.search(f)][
        :MAX_FACTS
    ]


async def store_memories(customer_id: uuid.UUID, run_id: uuid.UUID, facts: list[str]) -> int:
    """Save the facts the customer does not have yet; returns how many were new.

    Nothing is saved when the run already stored memories (a replayed node) or the customer was
    deleted. The customer row stays locked until commit, so a deletion that runs concurrently
    either sees these memories and removes them, or has committed first and is seen here.
    """
    if not facts:
        return 0
    embeddings = await embed_texts(facts)
    async with get_sessionmaker()() as session:
        customer = await session.scalar(
            select(Customer).where(Customer.id == customer_id).with_for_update(read=True)
        )
        if customer is None or customer.deleted_at is not None:
            return 0
        if await session.scalar(
            select(CustomerMemory.id).where(CustomerMemory.source_run_id == run_id).limit(1)
        ):
            return 0
        stored = 0
        for fact, embedding in zip(facts, embeddings, strict=True):
            duplicate = await session.scalar(
                select(CustomerMemory.id)
                .where(
                    CustomerMemory.customer_id == customer_id,
                    CustomerMemory.embedding.cosine_distance(embedding) < DUPLICATE_DISTANCE,
                )
                .limit(1)
            )
            if duplicate is None:
                session.add(
                    CustomerMemory(
                        customer_id=customer_id,
                        content=fact,
                        embedding=embedding,
                        source_run_id=run_id,
                    )
                )
                await session.flush()
                stored += 1
        await session.commit()
    return stored


async def extract_memories(state: GraphState) -> dict[str, Any]:
    """Remember durable facts from this run's exchange once the customer has their answer.

    The customer already has their reply, so a failure here is logged and never fails the run.
    """
    run_id = state["run_id"]
    try:
        async with get_sessionmaker()() as session:
            exchange = (
                await session.scalars(
                    select(Message).where(Message.run_id == run_id).order_by(Message.created_at)
                )
            ).all()
        transcript = "\n".join(
            f"{'Customer' if m.role == 'customer' else 'Agent'}: {m.content}" for m in exchange
        )
        model = get_chat_model("memory").with_structured_output(Memories)
        result = Memories.model_validate(
            await model.ainvoke([SystemMessage(prompts.MEMORY), HumanMessage(transcript)])
        )
        stored = await store_memories(state["customer_id"], run_id, clean_facts(result.facts))
        log.info("memories extracted", run_id=str(run_id), stored=stored)
    except Exception:
        log.exception("memory extraction failed", run_id=str(run_id))
    return {}
