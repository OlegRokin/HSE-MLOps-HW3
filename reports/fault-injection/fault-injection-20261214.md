# NimbusDesk Fault Injection Results

Date: 2026-12-14

## 1. Ollama outage

Action:
- Stopped Ollama using systemctl.
- Sent a read-only chat request through Agent API.

Observed:
- RAG retrieval completed.
- Agent API remained available.
- SSE returned event `error`.
- Error code: `agent_error`.
- Error type: `APIConnectionError`.

Recovery:
- Started Ollama.
- Verified `/api/version` returned version 0.40.22.
- Verified Ollama listened on 172.17.0.1:11434.

Result: PASS.

## 2. Domain API outage

Action:
- Stopped the domain-api Docker service.
- Requested current upload service status through the agent.

Observed:
- Agent API remained available.
- Tool `get_service_status` returned `tool_unavailable`.
- Underlying error: `ConnectError`.
- Agent informed the user that the dependency was unavailable.
- SSE completed without crashing the API.

Recovery:
- Started domain-api.
- `make health` returned ready.
- Database and Domain API checks returned ok.

Result: PASS.

## 3. Idempotent repeated confirmation

User: alice
Proposal ID: 41e90613-b5cb-4840-bede-88482e7ed3e6

First confirmation:
- Created ticket T-CEF5D1B69D1C.
- `replayed` was false.

Repeated confirmation:
- Returned ticket T-CEF5D1B69D1C again.
- `replayed` was true.

Database verification:
- Alice ticket count before: 2.
- Alice ticket count after: 3.
- Exactly one new ticket was created.

Result: PASS.

## 4. Limitations

The explicit `lost_write_response_once` fault injection
has not yet been simulated. The repeated-confirmation
test verifies idempotent replay after a successful creation,
not a network failure between database commit and response.
