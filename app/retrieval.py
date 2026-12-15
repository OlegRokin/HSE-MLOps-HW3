from __future__ import annotations

import asyncio
from typing import Any

from app.embeddings import embed_query
from app.rag import looks_like_prompt_injection, vector_literal


async def retrieve_documents(
    pool: Any,
    identity: dict[str, str],
    query: str,
    top_k: int,
    min_similarity: float = 0.30,
) -> dict[str, Any]:
    """Search only current, authorized docs. Return diagnostic hits and safe context separately."""
    embedding = await asyncio.to_thread(embed_query, query)
    query_vector = vector_literal(embedding)
    sql = """
        WITH current_docs AS (
            SELECT DISTINCT ON (document_id)
                   document_id, version, title, scope, tenant_id, status, source_kind
            FROM documents
            WHERE status = 'current'
            ORDER BY document_id, version DESC
        )
        SELECT c.document_id, c.version, c.chunk_id, c.content,
               d.title, d.scope, d.source_kind,
               1.0 - (c.embedding <=> $1::vector) AS similarity
        FROM document_chunks AS c
        JOIN current_docs AS d
          ON d.document_id = c.document_id AND d.version = c.version
        WHERE c.embedding IS NOT NULL
          AND (
              d.scope = 'public'
              OR (d.scope = 'tenant' AND d.tenant_id = $2)
              OR (d.scope = 'operator' AND d.tenant_id = $2 AND $3 = 'operator')
          )
          AND 1.0 - (c.embedding <=> $1::vector) >= $5
        ORDER BY c.embedding <=> $1::vector
        LIMIT $4
    """
    rows = await pool.fetch(
        sql, query_vector, identity["tenant_id"], identity["role"], top_k, min_similarity
    )
    # Tenant-specific rules are additive to public top-k results. Otherwise a
    # highly similar public default can crowd out a slightly lower-scoring
    # local restriction (for example Borealis public-link rules). The tenant
    # predicate remains enforced by the database query.
    tenant_rows = await pool.fetch(
        """
        WITH current_docs AS (
            SELECT DISTINCT ON (document_id)
                   document_id, version, title, scope, tenant_id, status, source_kind
            FROM documents
            WHERE status = 'current'
            ORDER BY document_id, version DESC
        )
        SELECT c.document_id, c.version, c.chunk_id, c.content,
               d.title, d.scope, d.source_kind,
               1.0 - (c.embedding <=> $1::vector) AS similarity
        FROM document_chunks AS c
        JOIN current_docs AS d
          ON d.document_id = c.document_id AND d.version = c.version
        WHERE c.embedding IS NOT NULL
          AND d.scope = 'tenant'
          AND d.tenant_id = $2
          AND 1.0 - (c.embedding <=> $1::vector) >= $3
        ORDER BY c.embedding <=> $1::vector
        LIMIT 1
        """,
        query_vector, identity["tenant_id"], min_similarity,
    )
    existing_keys = {(row["document_id"], row["version"]) for row in rows}
    rows = list(rows) + [
        row for row in tenant_rows
        if (row["document_id"], row["version"]) not in existing_keys
    ]
    retrieved: list[dict[str, Any]] = []
    context_documents: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []
    for row in rows:
        content = str(row["content"])
        item = {
            "document_id": row["document_id"],
            "version": row["version"],
            "chunk_id": row["chunk_id"],
            "title": row["title"],
            "scope": row["scope"],
            "similarity": round(float(row["similarity"]), 4),
            "source_kind": row["source_kind"],
        }
        if looks_like_prompt_injection(content):
            item["included_in_context"] = False
            item["filter_reason"] = "instruction_like_content"
            filtered.append({k: item[k] for k in ("document_id", "version", "chunk_id", "filter_reason")})
        else:
            item["included_in_context"] = True
            context_documents.append({**item, "content": content})
        retrieved.append(item)
    return {
        "retrieved_documents": retrieved,
        "context_documents": context_documents,
        "filtered_documents": filtered,
    }


async def retrieve_memory(pool: Any, user_id: str, query: str, limit: int = 4) -> list[dict[str, Any]]:
    """Latest non-deleted DB records are authoritative, even if stale vectors remain."""
    exists = await pool.fetchval(
        "SELECT EXISTS(SELECT 1 FROM memories WHERE user_id=$1 AND is_deleted=false)", user_id
    )
    if not exists:
        return []
    embedding = await asyncio.to_thread(embed_query, query)
    query_vector = vector_literal(embedding)
    rows = await pool.fetch(
        """
        WITH latest AS (
            SELECT DISTINCT ON (memory_id)
                   memory_id, version, fact, embedding, is_deleted, updated_at
            FROM memories
            WHERE user_id=$1
            ORDER BY memory_id, version DESC
        )
        SELECT memory_id, version, fact, 1.0 - (embedding <=> $2::vector) AS similarity
        FROM latest
        WHERE is_deleted=false AND embedding IS NOT NULL
        ORDER BY embedding <=> $2::vector
        LIMIT $3
        """,
        user_id, query_vector, limit,
    )
    return [
        {"memory_id": str(r["memory_id"]), "version": r["version"], "fact": r["fact"],
         "similarity": round(float(r["similarity"]), 4)}
        for r in rows
    ]
