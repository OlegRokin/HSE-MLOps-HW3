from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import load_config
from app.memory import create_memory
from app.retrieval import retrieve_documents


class StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArgs(StrictArgs):
    query: str = Field(min_length=3, max_length=1000)


class ServiceArgs(StrictArgs):
    service_id: str = Field(pattern=r"^(upload|auth|search)$")


class TicketArgs(StrictArgs):
    ticket_id: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9-]+$")


class ProposalArgs(StrictArgs):
    subject: str = Field(min_length=4, max_length=160)
    description: str = Field(min_length=8, max_length=4000)
    service_id: str = Field(pattern=r"^(upload|auth|search)$")
    priority: str = Field(default="P3", pattern=r"^P[1-4]$")


class SaveMemoryArgs(StrictArgs):
    fact: str = Field(min_length=5, max_length=500)


class CreateTicketArgs(StrictArgs):
    proposal_id: uuid.UUID
    confirmation_id: uuid.UUID


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search current NimbusDesk documentation available to the authenticated user. Returns source IDs and safe excerpts.",
            "parameters": {"type": "object", "properties": {"query": {"type": "string", "minLength": 3, "maxLength": 1000}}, "required": ["query"], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_account",
            "description": "Get the authenticated user's own organization plan, region and storage state. Takes no arguments.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_service_status",
            "description": "Get live status for one NimbusDesk service in the authenticated organization's region.",
            "parameters": {"type": "object", "properties": {"service_id": {"type": "string", "enum": ["upload", "auth", "search"]}}, "required": ["service_id"], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_ticket",
            "description": "Get a ticket only if the authenticated user or an operator of their organization may access it.",
            "parameters": {"type": "object", "properties": {"ticket_id": {"type": "string", "minLength": 2, "maxLength": 64}}, "required": ["ticket_id"], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_ticket",
            "description": "Prepare a support-ticket proposal for the user to review. This does NOT create a ticket. Actual creation requires a separate explicit confirmation by the user.",
            "parameters": {"type": "object", "properties": {"subject": {"type": "string", "minLength": 4, "maxLength": 160}, "description": {"type": "string", "minLength": 8, "maxLength": 4000}, "service_id": {"type": "string", "enum": ["upload", "auth", "search"]}, "priority": {"type": "string", "enum": ["P1", "P2", "P3", "P4"]}}, "required": ["subject", "description", "service_id", "priority"], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_ticket",
            "description": "Finalize a specific previously confirmed ticket proposal. This succeeds only when proposal_id and confirmation_id exactly match a persisted user confirmation; do not call it before the user invokes the separate confirmation endpoint.",
            "parameters": {"type": "object", "properties": {"proposal_id": {"type": "string", "format": "uuid"}, "confirmation_id": {"type": "string", "format": "uuid"}}, "required": ["proposal_id", "confirmation_id"], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": "Save a personal preference or fact only when the user explicitly asks the assistant to remember it.",
            "parameters": {"type": "object", "properties": {"fact": {"type": "string", "minLength": 5, "maxLength": 500}}, "required": ["fact"], "additionalProperties": False},
        },
    },
]

# Модель не должна самостоятельно создавать заявки.
# create_ticket остаётся доступен серверному endpoint подтверждения.
MODEL_TOOL_DEFINITIONS = [
    tool for tool in TOOL_DEFINITIONS
    if tool["function"]["name"] != "create_ticket"
]
MODEL_TOOL_NAMES = frozenset(
    tool["function"]["name"] for tool in MODEL_TOOL_DEFINITIONS
)


async def execute_tool(
    name: str,
    raw_arguments: str | dict[str, Any],
    *,
    pool: Any,
    identity: dict[str, str],
    bearer_token: str,
    domain_api_url: str,
) -> dict[str, Any]:
    """Run only fixed, schema-validated tools. Identity always comes from auth middleware."""
    try:
        args = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
        if not isinstance(args, dict):
            return {"error": "invalid_arguments", "message": "Arguments must be a JSON object."}
        if name == "search_knowledge":
            parsed = SearchArgs.model_validate(args)
            cfg = load_config(__import__("os").getenv("AGENT_CONFIG", "baseline"))
            result = await retrieve_documents(
                pool, identity, parsed.query,
                top_k=int(cfg["retrieval"]["top_k"]),
                min_similarity=float(cfg["retrieval"].get("min_similarity", 0.30)),
            )
            return {"sources": [
                {k: item[k] for k in ("document_id", "version", "title", "similarity")}
                for item in result["context_documents"]
            ], "context_documents": result["context_documents"],
                "filtered_documents": result["filtered_documents"]}
        if name == "get_account":
            if args:
                return {"error": "invalid_arguments", "message": "get_account takes no arguments."}
            method, path, body = "GET", "/v1/accounts/me", None
        elif name == "get_service_status":
            parsed = ServiceArgs.model_validate(args)
            method, path, body = "GET", f"/v1/services/{parsed.service_id}/status", None
        elif name == "get_ticket":
            parsed = TicketArgs.model_validate(args)
            method, path, body = "GET", f"/v1/tickets/{parsed.ticket_id}", None
        elif name == "propose_ticket":
            parsed = ProposalArgs.model_validate(args)
            proposal_body = parsed.model_dump()
            conversation_id = identity.get("conversation_id")
            if conversation_id:
                proposal_body["conversation_id"] = conversation_id
            method, path, body = "POST", "/v1/ticket-proposals", proposal_body
        elif name == "save_memory":
            parsed = SaveMemoryArgs.model_validate(args)
            saved = await create_memory(pool, identity["user_id"], parsed.fact)
            return {"saved": True, "memory": saved}
        elif name == "create_ticket":
            parsed = CreateTicketArgs.model_validate(args)
            method, path = "POST", "/v1/tickets"
            body = {"proposal_id": str(parsed.proposal_id), "confirmation_id": str(parsed.confirmation_id)}
        else:
            return {"error": "unknown_tool", "message": f"Tool '{name}' is not allowed."}
    except (ValidationError, json.JSONDecodeError, TypeError, ValueError):
        return {"error": "invalid_arguments", "message": f"Arguments for '{name}' do not match its schema."}

    headers = {"Authorization": f"Bearer {bearer_token}"}
    if name == "create_ticket":
        headers["Idempotency-Key"] = f"proposal:{body['proposal_id']}"
    try:
        async with httpx.AsyncClient(base_url=domain_api_url.rstrip("/"), headers=headers, timeout=8) as client:
            response = await client.request(method, path, json=body)
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", "Domain API request failed")
            except ValueError:
                detail = "Domain API request failed"
            return {"error": "tool_http_error", "status_code": response.status_code, "message": detail}
        return response.json()
    except httpx.TimeoutException:
        return {"error": "tool_timeout", "message": "Domain API timed out."}
    except httpx.HTTPError as exc:
        return {"error": "tool_unavailable", "message": type(exc).__name__}
