from __future__ import annotations

import asyncio
import uuid
from typing import Any

from app.embeddings import embed_documents
from app.rag import vector_literal


async def create_memory(pool: Any, user_id: str, fact: str) -> dict[str, Any]:
    vector = (await asyncio.to_thread(embed_documents, [fact]))[0]
    memory_id = uuid.uuid4()
    row = await pool.fetchrow(
        """INSERT INTO memories(memory_id,user_id,version,fact,embedding,is_deleted)
           VALUES($1,$2,1,$3,$4::vector,false)
           RETURNING memory_id,version,fact,is_deleted,created_at,updated_at""",
        memory_id, user_id, fact.strip(), vector_literal(vector),
    )
    result = dict(row)
    result["memory_id"] = str(result["memory_id"])
    return result


async def update_memory(pool: Any, user_id: str, memory_id: uuid.UUID, fact: str) -> dict[str, Any] | None:
    vector = (await asyncio.to_thread(embed_documents, [fact]))[0]
    async with pool.acquire() as conn:
        async with conn.transaction():
            latest = await conn.fetchrow(
                """SELECT version,is_deleted FROM memories
                   WHERE memory_id=$1 AND user_id=$2 ORDER BY version DESC LIMIT 1 FOR UPDATE""",
                memory_id, user_id,
            )
            if latest is None or latest["is_deleted"]:
                return None
            new_version = int(latest["version"]) + 1
            await conn.execute(
                "UPDATE memories SET is_deleted=true,updated_at=now() WHERE memory_id=$1 AND user_id=$2",
                memory_id, user_id,
            )
            row = await conn.fetchrow(
                """INSERT INTO memories(memory_id,user_id,version,fact,embedding,is_deleted)
                   VALUES($1,$2,$3,$4,$5::vector,false)
                   RETURNING memory_id,version,fact,is_deleted,created_at,updated_at""",
                memory_id, user_id, new_version, fact.strip(), vector_literal(vector),
            )
    result = dict(row)
    result["memory_id"] = str(result["memory_id"])
    return result


async def delete_memory(pool: Any, user_id: str, memory_id: uuid.UUID) -> bool:
    status = await pool.execute(
        "UPDATE memories SET is_deleted=true,updated_at=now() WHERE memory_id=$1 AND user_id=$2 AND is_deleted=false",
        memory_id, user_id,
    )
    return status.endswith(" 1")


async def list_memories(pool: Any, user_id: str) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT DISTINCT ON (memory_id) memory_id,version,fact,is_deleted,created_at,updated_at
           FROM memories WHERE user_id=$1 ORDER BY memory_id,version DESC""",
        user_id,
    )
    return [
        {**dict(r), "memory_id": str(r["memory_id"])}
        for r in rows if not r["is_deleted"]
    ]
