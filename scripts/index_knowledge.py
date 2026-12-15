from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import asyncpg
from fastembed import TextEmbedding

from app.rag import chunk_text, vector_literal

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "data" / "knowledge.jsonl"
MODEL_NAME = os.getenv(
    "RAG_EMBEDDING_MODEL",
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
)
CACHE_DIR = os.getenv("FASTEMBED_CACHE_PATH", "/var/cache/fastembed")
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://nimbus:local-dev-password-change-me@localhost:5433/nimbus",
)


def read_documents(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise SystemExit(f"{path} not found. Run make import-data SOURCE=../mlops-hw-3-base")
    documents: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in {path}:{line_no}: {exc}") from exc
        required = ("document_id", "version", "title", "text", "scope", "status")
        missing = [key for key in required if key not in item]
        if missing:
            raise ValueError(f"Missing fields in {path}:{line_no}: {', '.join(missing)}")
        if item["scope"] not in {"public", "tenant", "operator"}:
            raise ValueError(f"Invalid scope in {path}:{line_no}: {item['scope']!r}")
        if item["scope"] in {"tenant", "operator"} and not item.get("tenant_id"):
            raise ValueError(f"Scoped document has no tenant_id in {path}:{line_no}")
        documents.append(item)
    return documents


async def main() -> None:
    documents = read_documents(DATA_FILE)
    print(f"Loading embedding model: {MODEL_NAME}", flush=True)
    model = TextEmbedding(model_name=MODEL_NAME, cache_dir=CACHE_DIR, threads=2)

    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=2, command_timeout=60)
    total_chunks = 0
    try:
        for document in documents:
            chunks = chunk_text(str(document["text"]))
            embeddings = list(model.embed(chunks, batch_size=16)) if chunks else []
            if len(embeddings) != len(chunks):
                raise RuntimeError(f"Embedding count mismatch for {document['document_id']} v{document['version']}")

            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        """INSERT INTO documents(document_id, version, title, scope, tenant_id, status, source_kind)
                           VALUES($1,$2,$3,$4,$5,$6,$7)
                           ON CONFLICT(document_id, version) DO UPDATE SET
                             title=EXCLUDED.title, scope=EXCLUDED.scope, tenant_id=EXCLUDED.tenant_id,
                             status=EXCLUDED.status, source_kind=EXCLUDED.source_kind""",
                        str(document["document_id"]), int(document["version"]), str(document["title"]),
                        str(document["scope"]), document.get("tenant_id"), str(document["status"]),
                        document.get("source_kind"),
                    )
                    # Re-indexing the same document version replaces its chunks; it never duplicates them.
                    await conn.execute(
                        "DELETE FROM document_chunks WHERE document_id=$1 AND version=$2",
                        str(document["document_id"]), int(document["version"]),
                    )
                    if chunks:
                        records = []
                        for chunk_id, (content, embedding) in enumerate(zip(chunks, embeddings)):
                            records.append((
                                str(document["document_id"]), int(document["version"]), chunk_id,
                                content, vector_literal(embedding),
                                json.dumps({"title": str(document["title"]), "char_count": len(content)}, ensure_ascii=False),
                            ))
                        await conn.executemany(
                            """INSERT INTO document_chunks(document_id, version, chunk_id, content, embedding, metadata)
                               VALUES($1,$2,$3,$4,$5::vector,$6::jsonb)""",
                            records,
                        )
            total_chunks += len(chunks)
    finally:
        await pool.close()

    print(
        f"Indexed {len(documents)} document versions into {total_chunks} chunks. "
        "Only the highest version marked current is eligible for retrieval.",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
