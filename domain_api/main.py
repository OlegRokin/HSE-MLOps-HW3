from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any

import asyncpg
from fastapi import Depends, FastAPI, Header, HTTPException, Path
from pydantic import BaseModel, Field

from domain_api.security import payload_fingerprint, token_to_user

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://nimbus:local-dev-password-change-me@localhost:5433/nimbus")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # PostgreSQL may report "starting up" briefly after Docker marks the container healthy.
    for attempt in range(10):
        try:
            app.state.pool = await asyncpg.create_pool(
                DATABASE_URL, min_size=1, max_size=8, command_timeout=10
            )
            break
        except Exception:
            if attempt == 9:
                raise
            await asyncio.sleep(min(1 + attempt, 5))
    try:
        yield
    finally:
        await app.state.pool.close()


app = FastAPI(title="NimbusDesk Domain API", version="0.1.0", lifespan=lifespan)


class TicketProposalCreate(BaseModel):
    subject: str = Field(min_length=4, max_length=160)
    description: str = Field(min_length=8, max_length=4000)
    service_id: str = Field(pattern=r"^(upload|auth|search)$")
    priority: str = Field(default="P3", pattern=r"^P[1-4]$")
    conversation_id: uuid.UUID | None = None


class TicketCreate(BaseModel):
    proposal_id: uuid.UUID
    confirmation_id: uuid.UUID


async def get_connection():
    async with app.state.pool.acquire() as conn:
        yield conn


async def current_identity(
    authorization: Annotated[str | None, Header()] = None,
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, str]:
    scheme, _, token = (authorization or "").partition(" ")
    user_id = token_to_user(token.strip() if scheme.lower() == "bearer" else None)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")
    row = await conn.fetchrow(
        "SELECT user_id, tenant_id, role FROM identities WHERE user_id = $1", user_id
    )
    if not row:
        raise HTTPException(status_code=401, detail="Identity is not seeded")
    return dict(row)


@app.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health/ready")
async def ready(conn: asyncpg.Connection = Depends(get_connection)) -> dict[str, str]:
    await conn.execute("SELECT 1")
    return {"status": "ready", "database": "ok"}


@app.get("/v1/me")
async def me(identity: dict[str, str] = Depends(current_identity)) -> dict[str, str]:
    return identity


@app.get("/v1/accounts/me")
async def get_account(
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    row = await conn.fetchrow(
        "SELECT tenant_id, name, plan, region, storage_used_gib, storage_limit_gib FROM accounts WHERE tenant_id = $1",
        identity["tenant_id"],
    )
    if not row:
        raise HTTPException(status_code=404, detail="Account not found")
    return dict(row)


@app.get("/v1/services/{service_id}/status")
async def get_service_status(
    service_id: str = Path(pattern=r"^(upload|auth|search)$"),
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    account = await conn.fetchrow("SELECT region FROM accounts WHERE tenant_id = $1", identity["tenant_id"])
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    row = await conn.fetchrow(
        "SELECT service_id, region, status, incident_id, description FROM service_statuses WHERE service_id = $1 AND region = $2",
        service_id,
        account["region"],
    )
    if not row:
        raise HTTPException(status_code=404, detail="Service status not found")
    return dict(row)


@app.get("/v1/tickets/{ticket_id}")
async def get_ticket(
    ticket_id: str,
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT * FROM tickets WHERE ticket_id = $1", ticket_id)
    if not row:
        raise HTTPException(status_code=404, detail="Ticket not found")
    permitted = row["tenant_id"] == identity["tenant_id"] and (
        row["user_id"] == identity["user_id"] or identity["role"] == "operator"
    )
    if not permitted:
        raise HTTPException(status_code=403, detail="Ticket access denied")
    return {k: row[k] for k in ("ticket_id", "user_id", "tenant_id", "service_id", "subject", "description", "priority", "status", "created_at")}


@app.post("/v1/conversations/{conversation_id}/expire-pending-proposals")
async def expire_pending_proposals(
    conversation_id: uuid.UUID,
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    """Invalidate pending drafts in this user-owned conversation."""
    owner = await conn.fetchval(
        "SELECT 1 FROM conversations WHERE conversation_id=$1 AND user_id=$2",
        conversation_id, identity["user_id"],
    )
    if not owner:
        raise HTTPException(status_code=404, detail="Conversation not found")
    rows = await conn.fetch(
        """UPDATE ticket_proposals SET status='expired'
           WHERE user_id=$1 AND conversation_id=$2 AND status='pending'
           RETURNING proposal_id""",
        identity["user_id"], conversation_id,
    )
    return {"expired_count": len(rows), "proposal_ids": [str(row["proposal_id"]) for row in rows]}


@app.post("/v1/ticket-proposals", status_code=201)
async def create_ticket_proposal(
    body: TicketProposalCreate,
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    """Store the exact proposed text. This endpoint does not create a ticket."""
    proposal_id = uuid.uuid4()
    fingerprint = payload_fingerprint(body.subject, body.description, body.service_id, body.priority)
    async with conn.transaction():
        if body.conversation_id is not None:
            # A newer draft supersedes any still-pending draft in the same conversation.
            await conn.execute(
                """UPDATE ticket_proposals SET status='expired'
                   WHERE user_id=$1 AND conversation_id=$2 AND status='pending'""",
                identity["user_id"], body.conversation_id,
            )
        row = await conn.fetchrow(
            """INSERT INTO ticket_proposals
               (proposal_id, user_id, tenant_id, conversation_id, service_id, subject, description, priority, payload_hash, status)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,'pending')
               RETURNING proposal_id, user_id, tenant_id, conversation_id, service_id, subject, description, priority, status, created_at""",
            proposal_id, identity["user_id"], identity["tenant_id"], body.conversation_id, body.service_id,
            body.subject.strip(), body.description.strip(), body.priority, fingerprint,
        )
    return dict(row)


@app.post("/v1/ticket-proposals/{proposal_id}/confirm")
async def confirm_ticket_proposal(
    proposal_id: uuid.UUID,
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    """Explicit, separate confirmation. The generated id binds consent to this proposal."""
    confirmation_id = uuid.uuid4()
    row = await conn.fetchrow(
        """UPDATE ticket_proposals
           SET status='confirmed', confirmation_id=$3, confirmed_at=now()
           WHERE proposal_id=$1 AND user_id=$2 AND status='pending'
           RETURNING proposal_id, confirmation_id, subject, description, status, confirmed_at""",
        proposal_id, identity["user_id"], confirmation_id,
    )
    if row:
        return dict(row)
    # Idempotent confirmation retry: after a lost HTTP response, return the same consent ID.
    existing = await conn.fetchrow(
        """SELECT proposal_id, confirmation_id, subject, description, status, confirmed_at
           FROM ticket_proposals WHERE proposal_id=$1 AND user_id=$2
             AND status IN ('confirmed','consumed') AND confirmation_id IS NOT NULL""",
        proposal_id, identity["user_id"],
    )
    if not existing:
        raise HTTPException(status_code=409, detail="Proposal is missing, belongs to another user, or is no longer pending")
    return dict(existing)


@app.post("/v1/tickets", status_code=201)
async def create_ticket(
    body: TicketCreate,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
    identity: dict[str, str] = Depends(current_identity),
    conn: asyncpg.Connection = Depends(get_connection),
) -> dict[str, Any]:
    """Create exactly the proposal confirmed by this user; retries replay the prior result."""
    async with conn.transaction():
        existing = await conn.fetchrow(
            """SELECT ticket_id, user_id, tenant_id, service_id, subject, description, priority, status,
                      created_at, payload_hash
               FROM tickets WHERE user_id=$1 AND idempotency_key=$2""",
            identity["user_id"], idempotency_key,
        )
        if existing:
            proposal = await conn.fetchrow(
                "SELECT payload_hash FROM ticket_proposals WHERE proposal_id=$1 AND user_id=$2",
                body.proposal_id, identity["user_id"],
            )
            if not proposal or existing["payload_hash"] != proposal["payload_hash"]:
                raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different payload")
            result = {k: existing[k] for k in ("ticket_id", "user_id", "tenant_id", "service_id", "subject", "description", "priority", "status", "created_at")}
            result["replayed"] = True
            return result

        proposal = await conn.fetchrow(
            """SELECT proposal_id, user_id, tenant_id, service_id, subject, description, priority, payload_hash
               FROM ticket_proposals
               WHERE proposal_id=$1 AND user_id=$2 AND tenant_id=$3
                 AND status='confirmed' AND confirmation_id=$4
               FOR UPDATE""",
            body.proposal_id, identity["user_id"], identity["tenant_id"], body.confirmation_id,
        )
        if not proposal:
            raise HTTPException(status_code=409, detail="A valid confirmation for this exact proposal is required")

        ticket_id = f"T-{uuid.uuid4().hex[:12].upper()}"
        created = await conn.fetchrow(
            """INSERT INTO tickets
               (ticket_id, user_id, tenant_id, service_id, subject, description, priority,
                status, idempotency_key, payload_hash, confirmation_id)
               VALUES ($1,$2,$3,$4,$5,$6,$7,'open',$8,$9,$10)
               RETURNING ticket_id, user_id, tenant_id, service_id, subject, description, priority, status, created_at""",
            ticket_id, identity["user_id"], identity["tenant_id"], proposal["service_id"],
            proposal["subject"], proposal["description"], proposal["priority"],
            idempotency_key, proposal["payload_hash"], str(body.confirmation_id),
        )
        await conn.execute(
            "UPDATE ticket_proposals SET status='consumed' WHERE proposal_id=$1",
            body.proposal_id,
        )
        return dict(created)
