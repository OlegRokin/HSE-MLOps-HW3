from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from opentelemetry import trace
from pydantic import BaseModel, Field

from app.agent import (
    _is_live_status_question, _pick_service, answer_explicit_memory_question,
    answer_explicit_plan_question, answer_tenant_public_link_question,
    build_system_prompt, run_mock_agent, run_real_agent,
)
from app.config import load_config
from app.llm import create_client
from app.memory import create_memory, delete_memory, list_memories, update_memory
from app.retrieval import retrieve_documents, retrieve_memory
from app.tools import execute_tool
from app.telemetry import configure_telemetry, shutdown_telemetry
from domain_api.security import token_to_user

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://nimbus:local-dev-password-change-me@localhost:5433/nimbus")
DOMAIN_API_URL = os.getenv("DOMAIN_API_URL", "http://domain-api:8000")


@asynccontextmanager
async def lifespan(app: FastAPI):
    for attempt in range(10):
        try:
            app.state.pool = await asyncpg.create_pool(
                DATABASE_URL, min_size=1, max_size=8, command_timeout=20
            )
            break
        except Exception:
            if attempt == 9:
                raise
            await asyncio.sleep(min(1 + attempt, 5))
    try:
        yield
    finally:
        pool = getattr(app.state, "pool", None)
        if pool is not None:
            await pool.close()
        shutdown_telemetry(app)


app = FastAPI(title="NimbusDesk Agent API", version="0.3.0", lifespan=lifespan)
configure_telemetry(app)


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=3, max_length=1000)
    top_k: int | None = Field(default=None, ge=1, le=10)


class MemoryCreate(BaseModel):
    fact: str = Field(min_length=5, max_length=500)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: uuid.UUID | None = None


async def current_identity(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    scheme, _, token = (authorization or "").partition(" ")
    user_id = token_to_user(token.strip() if scheme.lower() == "bearer" else None)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")
    row = await request.app.state.pool.fetchrow(
        "SELECT user_id, tenant_id, role FROM identities WHERE user_id=$1", user_id
    )
    if row is None:
        raise HTTPException(status_code=401, detail="Identity is not seeded")
    return dict(row)


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def _is_proposal_edit_request(message: str) -> bool:
    """Recognize an explicit edit/revision of a support-ticket draft."""
    q = message.casefold()
    edit_intent = any(token in q for token in (
        "измени", "изменить", "измените", "поправь", "поправить",
        "исправь", "исправить", "отредактируй", "отредактировать",
        "скорректируй", "скорректировать",
    ))
    draft_reference = any(token in q for token in (
        "текст", "черновик", "предложени", "обращени",
    ))
    return edit_intent and draft_reference


def _load_agent_config() -> dict[str, Any]:
    name = os.getenv("AGENT_CONFIG", "baseline")
    try:
        return load_config(name)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Invalid AGENT_CONFIG") from exc


@app.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "alive"}


@app.get("/health")
async def health(request: Request) -> JSONResponse:
    checks: dict[str, Any] = {"database": "unknown", "domain_api": "unknown"}
    try:
        async with request.app.state.pool.acquire() as conn:
            await conn.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = "unavailable"
        checks["database_error_type"] = type(exc).__name__
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(f"{DOMAIN_API_URL.rstrip('/')}/health/ready")
            response.raise_for_status()
        checks["domain_api"] = "ok"
    except Exception as exc:
        checks["domain_api"] = "unavailable"
        checks["domain_api_error_type"] = type(exc).__name__
    provider = os.getenv("LLM_PROVIDER", "mock")
    checks["llm"] = "mock mode" if provider == "mock" else (
        "configured" if os.getenv("LLM_API_KEY") and os.getenv("LLM_MODEL") else "missing credentials/model"
    )
    ready = checks["database"] == "ok" and checks["domain_api"] == "ok"
    return JSONResponse(status_code=200 if ready else 503,
                        content={"status": "ready" if ready else "degraded", "checks": checks})


@app.post("/v1/knowledge/search")
async def search_knowledge(
    body: KnowledgeSearchRequest,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, Any]:
    config = _load_agent_config()
    top_k = body.top_k or int(config["retrieval"]["top_k"])
    min_similarity = float(config["retrieval"].get("min_similarity", 0.30))
    try:
        result = await retrieve_documents(
            request.app.state.pool, identity, body.query, top_k, min_similarity
        )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Knowledge retrieval unavailable ({type(exc).__name__})") from exc
    return {
        "query": body.query,
        "identity": {"user_id": identity["user_id"], "tenant_id": identity["tenant_id"], "role": identity["role"]},
        "config_version": config["version"],
        "index_version": "pgvector-current-documents-v1",
        "retrieval": {"top_k": top_k, "min_similarity": min_similarity},
        **result,
    }


@app.post("/v1/memories", status_code=201)
async def add_memory(
    body: MemoryCreate,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, Any]:
    try:
        return await create_memory(request.app.state.pool, identity["user_id"], body.fact.strip())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Memory storage unavailable ({type(exc).__name__})") from exc


@app.get("/v1/memories")
async def get_memories(
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, Any]:
    return {"memories": await list_memories(request.app.state.pool, identity["user_id"])}


@app.put("/v1/memories/{memory_id}")
async def edit_memory(
    memory_id: uuid.UUID,
    body: MemoryCreate,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, Any]:
    result = await update_memory(request.app.state.pool, identity["user_id"], memory_id, body.fact.strip())
    if result is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return result


@app.delete("/v1/memories/{memory_id}")
async def remove_memory(
    memory_id: uuid.UUID,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, bool]:
    deleted = await delete_memory(request.app.state.pool, identity["user_id"], memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": True}


@app.post("/v1/conversations", status_code=201)
async def create_conversation(
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, str]:
    conversation_id = uuid.uuid4()
    await request.app.state.pool.execute(
        "INSERT INTO conversations(conversation_id,user_id,tenant_id) VALUES($1,$2,$3)",
        conversation_id, identity["user_id"], identity["tenant_id"],
    )
    return {"conversation_id": str(conversation_id)}


@app.get("/v1/conversations")
async def get_conversations(
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, Any]:
    rows = await request.app.state.pool.fetch(
        """SELECT conversation_id,created_at,updated_at FROM conversations
           WHERE user_id=$1 ORDER BY updated_at DESC LIMIT 100""", identity["user_id"]
    )
    return {"conversations": [{**dict(r), "conversation_id": str(r["conversation_id"])} for r in rows]}


@app.get("/v1/conversations/{conversation_id}/messages")
async def get_messages(
    conversation_id: uuid.UUID,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
) -> dict[str, Any]:
    owner = await request.app.state.pool.fetchval(
        "SELECT 1 FROM conversations WHERE conversation_id=$1 AND user_id=$2",
        conversation_id, identity["user_id"],
    )
    if not owner:
        raise HTTPException(status_code=404, detail="Conversation not found")
    rows = await request.app.state.pool.fetch(
        """SELECT message_id,role,content,status,created_at FROM messages
           WHERE conversation_id=$1 ORDER BY created_at,message_id""", conversation_id
    )
    return {"conversation_id": str(conversation_id), "messages": [{**dict(r), "message_id": str(r["message_id"])} for r in rows]}


@app.post("/v1/chat/stream")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
    authorization: str | None = Header(default=None),
) -> StreamingResponse:
    config = _load_agent_config()
    request_id = uuid.uuid4()
    user_message_id = uuid.uuid4()
    assistant_message_id = uuid.uuid4()
    conversation_id = body.conversation_id or uuid.uuid4()
    pool = request.app.state.pool

    async with pool.acquire() as conn:
        async with conn.transaction():
            if body.conversation_id is None:
                await conn.execute(
                    "INSERT INTO conversations(conversation_id,user_id,tenant_id,active_request_id) VALUES($1,$2,$3,$4)",
                    conversation_id, identity["user_id"], identity["tenant_id"], request_id,
                )
                history_rows = []
            else:
                conversation = await conn.fetchrow(
                    "SELECT user_id,tenant_id FROM conversations WHERE conversation_id=$1 FOR UPDATE",
                    conversation_id,
                )
                if conversation is None or conversation["user_id"] != identity["user_id"]:
                    raise HTTPException(status_code=404, detail="Conversation not found")
                locked = await conn.fetchval(
                    """UPDATE conversations SET active_request_id=$2,updated_at=now()
                       WHERE conversation_id=$1 AND active_request_id IS NULL RETURNING conversation_id""",
                    conversation_id, request_id,
                )
                if not locked:
                    raise HTTPException(status_code=409, detail="Another request is already active in this conversation")
                history_rows = await conn.fetch(
                    """SELECT role,content FROM messages WHERE conversation_id=$1 AND status='completed'
                       AND role IN ('user','assistant') ORDER BY created_at DESC LIMIT $2""",
                    conversation_id, int(config["context"].get("max_history_messages", 8)),
                )
                history_rows = list(reversed(history_rows))
            await conn.execute(
                """INSERT INTO request_runs(request_id,conversation_id,user_id,config_version,status)
                   VALUES($1,$2,$3,$4,'running')""",
                request_id, conversation_id, identity["user_id"], config["version"],
            )
            await conn.execute(
                """INSERT INTO messages(message_id,conversation_id,role,content,status)
                   VALUES($1,$2,'user',$3,'completed')""",
                user_message_id, conversation_id, body.message,
            )
            await conn.execute(
                """INSERT INTO messages(message_id,conversation_id,role,content,status)
                   VALUES($1,$2,'assistant','', 'pending')""",
                assistant_message_id, conversation_id,
            )

    history = [{"role": r["role"], "content": r["content"]} for r in history_rows]
    scheme, _, bearer_token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not bearer_token:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")
    # The conversation ID is server-owned metadata for tool calls; it is
    # never exposed as a model-controlled function argument.
    tool_identity = {**identity, "conversation_id": str(conversation_id)}

    async def event_stream():
        output_parts: list[str] = []
        client = None
        try:
            yield _sse("meta", {"request_id": str(request_id), "conversation_id": str(conversation_id), "config_version": config["version"]})
            yield _sse("status", {"state": "retrieving_context"})
            started = asyncio.get_running_loop().time()
            timeout_seconds = float(config["agent"].get("max_duration_seconds", 45))
            async with asyncio.timeout(timeout_seconds):
                if _is_proposal_edit_request(body.message):
                    # Fail closed: if draft invalidation is unavailable, do not
                    # continue with an edit while an old draft may remain confirmable.
                    async with httpx.AsyncClient(
                        base_url=DOMAIN_API_URL.rstrip("/"), timeout=8
                    ) as lifecycle_client:
                        expire_response = await lifecycle_client.post(
                            f"/v1/conversations/{conversation_id}/expire-pending-proposals",
                            headers={"Authorization": f"Bearer {bearer_token}"},
                        )
                        expire_response.raise_for_status()
                top_k = int(config["retrieval"]["top_k"])
                min_similarity = float(config["retrieval"].get("min_similarity", 0.30))
                tracer = trace.get_tracer("nimbusdesk.agent")

                with tracer.start_as_current_span("rag.retrieve_documents") as span:
                    retrieved = await retrieve_documents(
                        pool, identity, body.message, top_k, min_similarity
                    )
                    span.set_attribute(
                        "rag.document_count",
                        len(retrieved.get("retrieved_documents", [])),
                    )
                    span.set_attribute(
                        "rag.filtered_document_count",
                        len(retrieved.get("filtered_documents", [])),
                    )

                with tracer.start_as_current_span("memory.retrieve") as span:
                    memories = await retrieve_memory(
                        pool, identity["user_id"], body.message,
                        limit=int(config["context"].get("max_memory_facts", 4)),
                    )
                    span.set_attribute("memory.fact_count", len(memories))
                system_prompt = build_system_prompt(identity, retrieved["context_documents"], memories)
                yield _sse("context", {
                    "sources": [{k: d[k] for k in ("document_id", "version", "similarity")} for d in retrieved["retrieved_documents"]],
                    "filtered_documents": retrieved["filtered_documents"],
                    "memory_count": len(memories),
                })
                provider = os.getenv("LLM_PROVIDER", "mock").lower()
                policy_answer = (
                    answer_tenant_public_link_question(
                        body.message, retrieved["context_documents"]
                    )
                    or answer_explicit_plan_question(
                        body.message, retrieved["context_documents"]
                    )
                )
                memory_answer = answer_explicit_memory_question(body.message, memories)

                async def deterministic_text_runner(text: str):
                    for offset in range(0, len(text), 48):
                        yield {"type": "token", "text": text[offset:offset + 48]}
                        await asyncio.sleep(0)

                async def deterministic_tool_runner(tool_calls, answer_builder):
                    results = {}
                    for tool_name, tool_args in tool_calls:
                        with trace.get_tracer("nimbusdesk.agent").start_as_current_span("agent.tool") as tool_span:
                            tool_span.set_attribute("tool.name", tool_name)
                            tool_result = await execute_tool(
                                tool_name, tool_args, pool=pool, identity=tool_identity,
                                bearer_token=bearer_token, domain_api_url=DOMAIN_API_URL,
                            )
                            tool_span.set_attribute("tool.success", "error" not in tool_result)
                        results[tool_name] = tool_result
                        yield {"type": "tool", "name": tool_name, "result": tool_result}
                    response_text = answer_builder(results)
                    async for token_event in deterministic_text_runner(response_text):
                        yield token_event

                ticket_match = re.search(r"\bT\d{3}\b", body.message, flags=re.IGNORECASE)
                if policy_answer is not None:
                    runner = deterministic_text_runner(policy_answer)
                elif memory_answer is not None:
                    runner = deterministic_text_runner(memory_answer)
                elif _is_live_status_question(body.message):
                    service_id = _pick_service(body.message)

                    def build_live_status_answer(results):
                        status_result = results.get("get_service_status", {})
                        if "status" not in status_result:
                            return "Не удалось получить актуальный статус сервиса. Попробуй обратиться в поддержку."
                        incident = status_result.get("incident_id")
                        incident_text = f", инцидент {incident}" if incident else ""
                        return (
                            f"Текущий статус сервиса {service_id} в регионе {status_result.get('region', 'не указан')}: "
                            f"{status_result['status']}{incident_text}. {status_result.get('description', '')}"
                        )

                    runner = deterministic_tool_runner(
                        [("get_account", {}), ("get_service_status", {"service_id": service_id})],
                        build_live_status_answer,
                    )
                elif ticket_match:
                    ticket_id = ticket_match.group(0).upper()

                    def build_ticket_answer(results):
                        ticket = results.get("get_ticket", {})
                        if "ticket_id" not in ticket:
                            return (
                                f"Не удалось получить обращение {ticket_id}: оно не найдено "
                                "или у текущего пользователя нет доступа."
                            )
                        status = str(ticket.get("status", "unknown"))
                        status_label = "открыто" if status.casefold() == "open" else status
                        return (
                            f"Обращение {ticket_id}: статус {status} ({status_label}), "
                            f"приоритет {ticket.get('priority', 'не указан')}. "
                            f"{ticket.get('subject', '')}"
                        )

                    runner = deterministic_tool_runner(
                        [("get_ticket", {"ticket_id": ticket_id})], build_ticket_answer
                    )
                elif provider == "mock":
                    runner = run_mock_agent(
                        query=body.message, pool=pool, identity=tool_identity, bearer_token=bearer_token,
                        domain_api_url=DOMAIN_API_URL, initial_retrieval=retrieved, memories=memories,
                    )
                elif provider in {"openai", "openai_compatible", "compatible"}:
                    client = create_client()
                    runner = run_real_agent(
                        query=body.message, history=history, system_prompt=system_prompt,
                        pool=pool, identity=tool_identity, bearer_token=bearer_token,
                        domain_api_url=DOMAIN_API_URL, config=config, client=client,
                    )
                else:
                    raise RuntimeError("LLM_PROVIDER must be mock or openai_compatible")

                yield _sse("status", {"state": "generating"})
                async for event in runner:
                    if event["type"] == "token":
                        output_parts.append(event["text"])
                        yield _sse("token", {"text": event["text"]})
                    elif event["type"] == "tool":
                        # Persist tool results for audit. Never persist bearer tokens.
                        await pool.execute(
                            """INSERT INTO messages(message_id,conversation_id,role,content,status)
                               VALUES($1,$2,'tool',$3,'completed')""",
                            uuid.uuid4(), conversation_id,
                            json.dumps({"name": event["name"], "result": event["result"]}, ensure_ascii=False, default=str),
                        )
                        yield _sse("tool", {"name": event["name"], "result": event["result"]})
                answer = "".join(output_parts).strip()
                if not answer:
                    answer = "Не удалось сформировать ответ. Попробуй переформулировать вопрос."
                    output_parts = [answer]
                    yield _sse("token", {"text": answer})
                await pool.execute(
                    "UPDATE messages SET content=$2,status='completed' WHERE message_id=$1",
                    assistant_message_id, answer,
                )
                await pool.execute(
                    "UPDATE request_runs SET status='completed',finished_at=now() WHERE request_id=$1",
                    request_id,
                )
                terminal_status = "completed"
                elapsed_ms = round((asyncio.get_running_loop().time() - started) * 1000, 1)
                yield _sse("completed", {"request_id": str(request_id), "conversation_id": str(conversation_id), "duration_ms": elapsed_ms})
        except asyncio.CancelledError:
            await pool.execute("UPDATE messages SET status='cancelled' WHERE message_id=$1 AND status='pending'", assistant_message_id)
            await pool.execute("UPDATE request_runs SET status='cancelled',finished_at=now() WHERE request_id=$1", request_id)
            raise
        except TimeoutError:
            message = "Превышено максимально допустимое время обработки запроса. Попробуй разделить вопрос на несколько частей."
            if not output_parts:
                output_parts.append(message)
                yield _sse("token", {"text": message})
            await pool.execute("UPDATE messages SET content=$2,status='failed' WHERE message_id=$1", assistant_message_id, "".join(output_parts))
            await pool.execute("UPDATE request_runs SET status='limit_reached',finished_at=now(),error_type='TimeoutError' WHERE request_id=$1", request_id)
            yield _sse("error", {"request_id": str(request_id), "code": "time_limit", "message": message})
        except Exception as exc:
            message = "Не удалось обработать запрос из-за временной ошибки зависимости. Попробуй ещё раз."
            await pool.execute("UPDATE messages SET content=$2,status='failed' WHERE message_id=$1", assistant_message_id, "".join(output_parts))
            await pool.execute("UPDATE request_runs SET status='failed',finished_at=now(),error_type=$2 WHERE request_id=$1", request_id, type(exc).__name__)
            yield _sse("error", {"request_id": str(request_id), "code": "agent_error", "message": message, "error_type": type(exc).__name__})
        finally:
            if client is not None:
                await client.close()
            await pool.execute(
                "UPDATE conversations SET active_request_id=NULL,updated_at=now() WHERE conversation_id=$1 AND active_request_id=$2",
                conversation_id, request_id,
            )

    return StreamingResponse(
        event_stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@app.post("/v1/ticket-proposals/{proposal_id}/confirm")
async def confirm_and_create_ticket(
    proposal_id: uuid.UUID,
    request: Request,
    identity: dict[str, str] = Depends(current_identity),
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Explicit action endpoint. LLM cannot call it; a human/client must invoke it."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Invalid or missing bearer token")
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": f"proposal:{proposal_id}"}
    async with httpx.AsyncClient(base_url=DOMAIN_API_URL.rstrip("/"), timeout=12) as client:
        confirm = await client.post(f"/v1/ticket-proposals/{proposal_id}/confirm", headers={"Authorization": headers["Authorization"]})
        if confirm.status_code >= 400:
            raise HTTPException(status_code=confirm.status_code, detail=confirm.json().get("detail", "Confirmation failed"))
        confirmation = confirm.json()
    ticket = await execute_tool(
        "create_ticket",
        {"proposal_id": str(proposal_id), "confirmation_id": confirmation["confirmation_id"]},
        pool=request.app.state.pool, identity=identity, bearer_token=token,
        domain_api_url=DOMAIN_API_URL,
    )
    if "ticket_id" not in ticket:
        status = int(ticket.get("status_code", 502))
        raise HTTPException(status_code=status if 400 <= status < 600 else 502,
                            detail=ticket.get("message", "Ticket creation failed"))
    return {"confirmed": True, "ticket": ticket}
