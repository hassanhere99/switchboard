import re
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from switchboard.kb.embeddings import embed_texts
from switchboard.models import KbChunk

CHUNK_TARGET_CHARS = 800

_HEADING = re.compile(r"^#{1,6} ", re.MULTILINE)


def chunk_markdown(text: str) -> list[str]:
    """Split on headings, then pack paragraphs of oversized sections up to the target size.

    Every chunk of a split section repeats its heading so it stays meaningful on its own.
    """
    starts = [m.start() for m in _HEADING.finditer(text)]
    sections = [text[a:b].strip() for a, b in zip([0, *starts], [*starts, len(text)], strict=True)]
    chunks: list[str] = []
    for section in filter(None, sections):
        if len(section) <= CHUNK_TARGET_CHARS:
            chunks.append(section)
            continue
        heading = section.splitlines()[0] if section.startswith("#") else ""
        body = section.removeprefix(heading).strip() if heading else section
        current = ""
        for paragraph in re.split(r"\n\s*\n", body):
            candidate = f"{current}\n\n{paragraph}" if current else paragraph
            if current and len(heading) + len(candidate) > CHUNK_TARGET_CHARS:
                chunks.append(f"{heading}\n\n{current}".strip())
                current = paragraph
            else:
                current = candidate
        chunks.append(f"{heading}\n\n{current}".strip())
    return chunks


def doc_title(text: str, fallback: str) -> str:
    match = re.match(r"# (.+)", text)
    return match.group(1).strip() if match else fallback


async def ingest_document(session: AsyncSession, slug: str, text: str) -> int:
    """Replace the chunks of one document. Safe to re-run; returns the chunk count."""
    chunks = chunk_markdown(text)
    title = doc_title(text, slug)
    embeddings = await embed_texts(chunks)
    rows = [
        {
            "doc_slug": slug,
            "title": title,
            "chunk_index": index,
            "content": content,
            "embedding": embedding,
        }
        for index, (content, embedding) in enumerate(zip(chunks, embeddings, strict=True))
    ]
    statement = insert(KbChunk).values(rows)
    await session.execute(
        statement.on_conflict_do_update(
            constraint="uq_kb_chunks_doc_slug_chunk_index",
            set_={c: statement.excluded[c] for c in ("title", "content", "embedding")},
        )
    )
    await session.execute(
        delete(KbChunk).where(KbChunk.doc_slug == slug, KbChunk.chunk_index >= len(chunks))
    )
    return len(chunks)


def load_documents(directory: Path) -> dict[str, str]:
    return {path.stem: path.read_text() for path in sorted(directory.glob("*.md"))}
