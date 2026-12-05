from langchain_core.tools import tool
from sqlalchemy import select

from switchboard.db import get_sessionmaker
from switchboard.kb.embeddings import embed_texts
from switchboard.models import KbChunk

TOP_K = 3


@tool
async def search_kb(query: str) -> str:
    """Search the Acme Cloud help center and policies. Use plain words describing the question."""
    [embedding] = await embed_texts([query])
    async with get_sessionmaker()() as session:
        chunks = (
            await session.scalars(
                select(KbChunk).order_by(KbChunk.embedding.cosine_distance(embedding)).limit(TOP_K)
            )
        ).all()
    if not chunks:
        return "No matching articles found."
    return "\n\n".join(f"[{chunk.title}]\n{chunk.content}" for chunk in chunks)
