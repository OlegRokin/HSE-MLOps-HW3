from __future__ import annotations

import os
from functools import lru_cache
from typing import Iterable, Any

MODEL_NAME = os.getenv(
    "RAG_EMBEDDING_MODEL",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
)
CACHE_DIR = os.getenv("FASTEMBED_CACHE_PATH", "/var/cache/fastembed")


@lru_cache(maxsize=1)
def get_embedding_model() -> Any:
    """Lazy CPU embedding model. Import and download occur only on real embedding calls."""
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=MODEL_NAME, cache_dir=CACHE_DIR, threads=2)


def embed_query(text: str) -> list[float]:
    model = get_embedding_model()
    return [float(x) for x in next(iter(model.query_embed(text)))]


def embed_documents(texts: Iterable[str]) -> list[list[float]]:
    model = get_embedding_model()
    return [[float(x) for x in vector] for vector in model.embed(list(texts), batch_size=16)]
