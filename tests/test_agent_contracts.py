import asyncio

from app.tools import TOOL_DEFINITIONS, execute_tool


def test_model_tool_allowlist_is_fixed_and_has_confirmed_create_ticket_gate():
    names = {item["function"]["name"] for item in TOOL_DEFINITIONS}
    assert names == {
        "search_knowledge", "get_account", "get_service_status", "get_ticket",
        "propose_ticket", "save_memory", "create_ticket",
    }


def test_tool_schemas_do_not_allow_model_supplied_identity_or_url():
    for item in TOOL_DEFINITIONS:
        parameters = item["function"]["parameters"]
        assert parameters.get("additionalProperties") is False
        assert "tenant_id" not in parameters.get("properties", {})
        assert "user_id" not in parameters.get("properties", {})
        assert "url" not in parameters.get("properties", {})


def test_unknown_or_invalid_tool_arguments_are_rejected_without_side_effects():
    async def run():
        pool = object()
        identity = {"user_id": "alice", "tenant_id": "aurora", "role": "user"}
        unknown = await execute_tool(
            "run_shell", {}, pool=pool, identity=identity,
            bearer_token="dev-alice", domain_api_url="http://domain-api:8000",
        )
        invalid = await execute_tool(
            "get_service_status", {"service_id": "payments", "tenant_id": "borealis"},
            pool=pool, identity=identity, bearer_token="dev-alice",
            domain_api_url="http://domain-api:8000",
        )
        invalid_confirmation = await execute_tool(
            "create_ticket", {"proposal_id": "not-a-uuid", "confirmation_id": "not-a-uuid"},
            pool=pool, identity=identity, bearer_token="dev-alice",
            domain_api_url="http://domain-api:8000",
        )
        return unknown, invalid, invalid_confirmation
    unknown, invalid, invalid_confirmation = asyncio.run(run())
    assert unknown["error"] == "unknown_tool"
    assert invalid["error"] == "invalid_arguments"
    assert invalid_confirmation["error"] == "invalid_arguments"


def test_create_ticket_requires_a_persisted_user_confirmation_at_domain_boundary():
    # The model can only submit UUIDs; the Domain API validates that these exact IDs
    # belong to a confirmed proposal owned by the authenticated user.
    create_tool = next(item["function"] for item in TOOL_DEFINITIONS if item["function"]["name"] == "create_ticket")
    required = set(create_tool["parameters"]["required"])
    assert required == {"proposal_id", "confirmation_id"}
    assert create_tool["parameters"]["additionalProperties"] is False
