import asyncio

import app.agent as agent


IDENTITY = {"user_id": "alice", "tenant_id": "aurora", "role": "user"}


def run_agent(query, contexts, memories=None):
    calls = []

    async def fake_execute_tool(name, args, **kwargs):
        calls.append((name, args))
        if name == "get_account":
            return {"name": "Aurora", "plan": "Team", "region": "eu"}
        if name == "get_service_status":
            return {"service_id": args["service_id"], "region": "eu", "status": "degraded",
                    "incident_id": "INC-17", "description": "Увеличено время загрузки."}
        if name == "propose_ticket":
            return {"proposal_id": "00000000-0000-0000-0000-000000000001",
                    "subject": args["subject"], "description": args["description"]}
        return {"saved": True}

    original = agent.execute_tool
    agent.execute_tool = fake_execute_tool

    async def collect():
        events = []
        async for event in agent.run_mock_agent(
            query=query, pool=None, identity=IDENTITY, bearer_token="dev-alice",
            domain_api_url="http://domain-api:8000",
            initial_retrieval={"context_documents": contexts}, memories=memories or [],
        ):
            events.append(event)
        return events

    try:
        events = asyncio.run(collect())
    finally:
        agent.execute_tool = original
    text = "".join(e.get("text", "") for e in events if e["type"] == "token")
    return calls, events, text


def test_upload_limit_question_uses_rag_not_account_tool():
    contexts = [{"document_id": "upload_limits", "version": 2, "title": "Размер загружаемого файла",
                 "content": "Максимальный размер одного файла: Starter — 100 МиБ, Team — 1024 МиБ, Business — 10240 МиБ."}]
    calls, events, text = run_agent("Можно ли загрузить файл 800 МиБ на тарифе Team?", contexts)
    assert calls == []
    assert "1024 МиБ" in text
    assert "800 МиБ укладывается в лимит" in text
    assert "upload_limits" in text and "версия 2" in text


def test_upload_status_plural_uses_live_tools():
    calls, events, text = run_agent("Есть ли сейчас проблемы с загрузкой файлов у нас?", [])
    assert [name for name, _ in calls] == ["get_account", "get_service_status"]
    assert calls[1][1] == {"service_id": "upload"}
    assert "degraded" in text
    assert "INC-17" in text


def test_current_plan_question_uses_account_tool():
    calls, _, text = run_agent("Проверь фактический тариф нашей организации.", [])
    assert [name for name, _ in calls] == ["get_account"]
    assert "Team" in text


def test_memory_is_not_injected_into_unrelated_status_answer():
    calls, _, text = run_agent(
        "Есть ли сейчас проблемы с загрузкой файлов у нас?", [],
        [{"fact": "Предпочитаю инструкции для Linux"}],
    )
    assert "Предпочитаю инструкции для Linux" not in text
