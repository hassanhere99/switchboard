import math
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.kb.embeddings import EMBEDDING_DIM, embed_texts, fake_embedding
from switchboard.kb.ingest import CHUNK_TARGET_CHARS, chunk_markdown, ingest_document
from switchboard.models import KbChunk
from switchboard.seed import seed


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_fake_embedding_is_deterministic_and_normalised() -> None:
    vector = fake_embedding("How do I get a refund?")
    assert len(vector) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0)
    assert vector == fake_embedding("How do I get a refund?")


def test_fake_embedding_similar_text_is_closer() -> None:
    query = fake_embedding("reset my password")
    similar = fake_embedding("Resetting your password with the reset link")
    unrelated = fake_embedding("API requests per minute for the Enterprise plan")
    assert cosine(query, similar) > cosine(query, unrelated)


def test_fake_embedding_empty_text_is_usable() -> None:
    assert math.isclose(sum(x * x for x in fake_embedding("")), 1.0)


async def test_embed_texts_uses_fake_provider() -> None:
    vectors = await embed_texts(["a", "b"])
    assert [len(v) for v in vectors] == [EMBEDDING_DIM, EMBEDDING_DIM]


def test_chunk_markdown_splits_on_headings() -> None:
    text = "# Title\n\nIntro.\n\n## One\n\nFirst.\n\n## Two\n\nSecond."
    assert chunk_markdown(text) == ["# Title\n\nIntro.", "## One\n\nFirst.", "## Two\n\nSecond."]


def test_chunk_markdown_splits_long_sections_and_repeats_heading() -> None:
    paragraphs = [f"Paragraph {i}. " + "word " * 40 for i in range(10)]
    chunks = chunk_markdown("## Long\n\n" + "\n\n".join(paragraphs))
    assert len(chunks) > 1
    assert all(chunk.startswith("## Long") and len(chunk) <= CHUNK_TARGET_CHARS for chunk in chunks)
    assert "".join(chunks).count("Paragraph") == 10


async def test_reingest_removes_stale_chunks(session: AsyncSession) -> None:
    await ingest_document(session, "doc", "# Doc\n\n## A\n\nalpha\n\n## B\n\nbeta")
    await ingest_document(session, "doc", "# Doc\n\n## A\n\nalpha changed")
    rows = (await session.execute(select(KbChunk.content).order_by(KbChunk.chunk_index))).scalars()
    assert list(rows) == ["# Doc", "## A\n\nalpha changed"]


async def test_vector_search_finds_refund_policy(session: AsyncSession, seed_dir: Path) -> None:
    await seed(session, seed_dir)
    (query,) = await embed_texts(["refund"])
    top = (
        await session.execute(
            select(KbChunk).order_by(KbChunk.embedding.cosine_distance(query)).limit(3)
        )
    ).scalars()
    assert {chunk.doc_slug for chunk in top} == {"refund-policy"}


async def test_refund_policy_states_limit_and_window(session: AsyncSession, seed_dir: Path) -> None:
    await seed(session, seed_dir)
    content = (
        (await session.execute(select(KbChunk.content).where(KbChunk.doc_slug == "refund-policy")))
        .scalars()
        .all()
    )
    text = "\n".join(content)
    assert "$50.00" in text
    assert "30 days" in text
