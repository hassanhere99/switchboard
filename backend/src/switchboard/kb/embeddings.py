import hashlib
import math
import re

from openai import AsyncOpenAI

from switchboard.config import get_settings

EMBEDDING_DIM = 1536
OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"

_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a an and are as at be by can do for from how i in is it my of on or our so that the to we "
    "what when where which with you your".split()
)


def fake_embedding(text: str) -> list[float]:
    """Hashed bag-of-words, L2-normalised, so texts sharing words are close in cosine distance.

    Stopwords are skipped, or short heading-only chunks win questions that say "your".
    """
    vector = [0.0] * EMBEDDING_DIM
    for word in _WORD.findall(text.lower()):
        if word in _STOPWORDS:
            continue
        digest = hashlib.blake2b(word.encode(), digest_size=4).digest()
        vector[int.from_bytes(digest) % EMBEDDING_DIM] += 1.0
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0:
        # An all-zero vector has undefined cosine distance in pgvector.
        vector[0] = 1.0
        return vector
    return [x / norm for x in vector]


async def embed_texts(texts: list[str]) -> list[list[float]]:
    settings = get_settings()
    if settings.embeddings_provider == "fake":
        return [fake_embedding(text) for text in texts]
    client = AsyncOpenAI(
        api_key=settings.openai_api_key,
        timeout=settings.llm_timeout_s,
        max_retries=settings.llm_max_retries,
    )
    response = await client.embeddings.create(model=OPENAI_EMBEDDING_MODEL, input=texts)
    return [item.embedding for item in response.data]
