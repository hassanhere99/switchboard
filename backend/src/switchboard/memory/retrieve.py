import uuid

from sqlalchemy import select

from switchboard.db import get_sessionmaker
from switchboard.kb.embeddings import embed_texts
from switchboard.models import CustomerMemory

TOP_K = 5


async def relevant_memories(customer_id: uuid.UUID, query: str) -> list[str]:
    """The customer's own memories closest to the query. Never reads another customer's."""
    [embedding] = await embed_texts([query])
    async with get_sessionmaker()() as session:
        return list(
            await session.scalars(
                select(CustomerMemory.content)
                .where(CustomerMemory.customer_id == customer_id)
                .order_by(CustomerMemory.embedding.cosine_distance(embedding))
                .limit(TOP_K)
            )
        )
