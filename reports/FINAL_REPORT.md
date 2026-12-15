# NimbusDesk — MLOps HW3 Final Report

Дата: 14–15 декабря 2026 г.

## 1. Release information

Active application configuration: baseline-0.1.0

Deployed Docker release candidate: hw3-rc-0.2.0

- LLM provider: openai_compatible
- Local model: qwen2.5:3b-instruct
- RAG backend: PostgreSQL + pgvector
- Embedding model: paraphrase-multilingual-MiniLM-L12-v2
- Embedding dimension: 384
- Retrieval top_k: 3
- Vector/document index: 27 chunks
- API framework: FastAPI
- Database: PostgreSQL 16 + pgvector 0.8.7
- Observability: OpenTelemetry + Jaeger

The application uses a locally hosted LLM through Ollama.
No paid external LLM API is required.

## 2. Architecture and implemented features

Implemented components:

- Domain API and Agent API.
- Authenticated tenant-aware requests.
- RAG retrieval with document version filtering.
- Tenant and operator access controls.
- Prompt injection filtering.
- Long-term user memory with versioning and deletion.
- Tool/function calling.
- SSE streaming responses.
- Ticket proposal and explicit confirmation workflow.
- Idempotent ticket creation.
- Request/message persistence in PostgreSQL.
- OpenTelemetry tracing exported to Jaeger.
- Health and readiness checks.

The model cannot invoke create_ticket directly.
Ticket creation is available through the separate confirmation endpoint.

## 3. Unit tests

Latest command: make test

Result:
18 passed.

Unit tests were repeated after the OpenTelemetry changes and during final release verification.

## 4. Custom Agent Evaluation

Evaluation dataset:
data/custom_agent_eval.jsonl

Scope:
12 custom read-only scenarios, each executed twice.
Total: 24 requests to the real local Qwen model.

Selected baseline results:

- Passed: 24/24
- Pass rate: 100%
- Median latency: 3581.2 ms
- p95 latency: 6351.8 ms
- Config version: baseline-0.1.0

The first evaluation produced 21/24.
Two failures were caused by overly literal substring criteria:
- "3" versus "три".
- "браузер" versus "веб-интерфейс".

The criteria were updated to accept equivalent factual wording.
The subsequent baseline run passed 24/24.

This section documents the initial custom read-only evaluation subset. It is distinct from the complete official stateful evaluation, which was subsequently executed on 2026-12-15. The official suite passed 24/24 scenarios with 0 failures and 0 blocked cases. See reports/eval/official-eval-20261215T015030.md.

Raw reports:
- reports/eval/agent-eval-20261214T202636Z.json
- reports/eval/agent-eval-20261214T202636Z.md

## 5. Baseline versus candidate

The experiment changed retrieval.top_k:
- Baseline: 3
- Candidate: 5

Other configuration parameters were unchanged.

Candidate evaluation:
- Passed: 20/24
- Pass rate: 83.3%
- Median latency: 3496.2 ms
- p95 latency: 8046.5 ms

Observed candidate failures:
- Rate-limit question: the model focused on the user's actual Team plan instead of answering the question's Business-plan condition.
- Aurora link policy: the model retrieved the relevant documents but incorrectly stated that the information was unavailable.

Baseline was selected because it showed better end-to-end agent evaluation results and a lower p95 latency.

The retrieval experiment also showed that top_k=5 can improve recall for some tenant-specific queries. For example, Borealis-specific rules appeared in one tested query at top_k=5 but not top_k=3.

This is a small experiment, not a statistically conclusive benchmark.

## 6. Load testing

Custom load test:
scripts/load_test.py

Total requests: 13.
All 13 requests completed successfully.

Results:

| Concurrency | Requests | Successful | p50 ms | p95 ms |
|---:|---:|---:|---:|---:|
| 1 | 1 | 1 | 10968.1 | 10968.1 |
| 4 | 4 | 4 | 9820.1 | 13133.4 |
| 8 | 8 | 8 | 14405.2 | 20535.6 |

No failed requests were observed.

The sample is small and should be treated as a preliminary local load test, not a production capacity guarantee.

Raw reports:
- reports/load/load-20261214T203803Z.json
- reports/load/load-20261214T203803Z.md

## 7. Observability and tracing

OpenTelemetry instrumentation was added to the Agent API.

Jaeger successfully received traces for real chat requests.

Verified span operations:
- POST /v1/chat/stream
- rag.retrieve_documents
- memory.retrieve
- llm.stream_completion
- agent.tool

One inspected trace contained 87 spans.

Trace ID:
d9199c688693972e69241f7b571897f8

Measured spans:
- Chat HTTP request: 10061.6 ms
- RAG retrieval: 2394.5 ms
- Memory retrieval: 18.7 ms
- First LLM call: 5284.1 ms
- Tool execution: 30.4 ms
- Second LLM call: 2071.9 ms

Trace artifact:
artifacts/traces/chat-tool-d9199c688693972e69241f7b571897f8.json

Jaeger UI: http://localhost:16686

## 8. Fault injection and recovery

### Ollama outage

Ollama was stopped using systemd.

Observed:
- Agent API remained available.
- Chat request returned SSE error.
- Error type: APIConnectionError.
- Ollama was restarted successfully.
- API version endpoint returned 0.40.22.

Result: PASS.

### Domain API outage

Domain API Docker service was stopped.

Observed:
- Agent API remained available.
- get_service_status returned tool_unavailable.
- Underlying error: ConnectError.
- The agent informed the user about dependency unavailability.
- SSE completed without crashing the API.

Domain API was restarted.
Health checks returned ready.

Result: PASS.

### Ticket idempotency

Proposal:
41e90613-b5cb-4840-bede-88482e7ed3e6

First confirmation:
T-CEF5D1B69D1C

Repeated confirmation:
T-CEF5D1B69D1C

The second response contained:
replayed=true

Database ticket count for Alice:
- Before: 2
- After: 3

Exactly one new ticket was created.

Result: PASS.

The manual fault-injection checks above preceded the full stateful evaluation.

The lost-response scenario was subsequently tested in official case eval-17 on 2026-12-15:

- The fault proxy was explicitly armed to lose one write response.
- The first confirmation response failed with RemoteProtocolError / HTTP 502.
- Retrying the same confirmation returned the ticket ID.
- Database verification confirmed that exactly one new ticket existed.

Result: PASS.

Detailed evidence:
reports/eval/official-eval-20261215T015030.md

Detailed report:
reports/fault-injection/fault-injection-20261214.md

## 9. Persistence verification

One existing Alice conversation was inspected before and after restarting Agent API.

- Messages before restart: 3
- Messages after restart: 3
- Content and message IDs fingerprint unchanged.

Result: PASS.

Snapshot:
reports/release/conversation-before-restart.json

PostgreSQL volumes were preserved.

## 10. Release and rollback

### Deployed release

Selected Docker release candidate:
hw3-rc-0.2.0

Agent API image:
nimbusdesk-hw3-agent-api:hw3-rc-0.2.0

Agent API image ID:
sha256:1b32b5049231d8817e0387d1f925e14f60727512aab4e4d0a7f22b950181742d

Domain API image:
nimbusdesk-hw3-domain-api:hw3-rc-0.2.0

The running Agent API container image ID was verified to match the RC image ID.

The active application configuration remains baseline-0.1.0.
This configuration label is separate from the Docker release image tag.

### Preserved rollback images

Agent API baseline:
nimbusdesk-hw3-agent-api:hw3-baseline-0.1.0

Domain API baseline:
nimbusdesk-hw3-domain-api:hw3-baseline-0.1.0

The previous Agent API RC image was also retained:
nimbusdesk-hw3-agent-api:hw3-rc-0.2.0-pre-upload-fix

### Rollback procedure

Rollback instructions:
reports/release/ROLLBACK.md

The procedure restores application images without deleting PostgreSQL
data or Docker volumes.

The database migration adds a nullable conversation_id column and an index.
A routine application image rollback does not require restoring the database.

The database backup is retained separately.

The rollback procedure is documented but has not been tested live.

## 11. Final health verification

Final checks:

- Agent API: healthy.
- Domain API: healthy.
- PostgreSQL: healthy.
- LLM: configured.
- Unit tests: 18 passed.
- Active config: baseline.
- Retrieval top_k: 3.

## 12. Known limitations and remaining work

The following limitations remain:

1. The rollback procedure is documented, but a live rollback has not been exercised.
2. The load test completed 13/13 requests successfully, but this is not a production-scale capacity benchmark.
3. The baseline-versus-candidate comparison is limited and should not be treated as a statistically rigorous experiment.
4. The solution was verified in a local WSL2/Docker environment using Ollama and a local LLM. Production infrastructure and external paid LLM providers were not tested.

These limitations do not invalidate the completed functional evaluation.

## 13. Conclusion

NimbusDesk implements a support agent with:

- Local LLM inference through Ollama.
- Retrieval-augmented generation (RAG).
- Conversation and persistent memory.
- Domain tools and ticket proposal workflows.
- User and tenant access controls.
- SSE streaming responses.
- Idempotent action confirmation and failure handling.
- OpenTelemetry tracing.
- Automated evaluation and load testing.

### Final verification results

- Official evaluation: 24/24 PASS, 0 FAIL, 0 BLOCKED.
- Evaluation Agent API tests: 18/18 PASS.
- Main Agent API tests: 18/18 PASS.
- Main Compose health: READY.
- Main Agent API container: healthy.
- Domain API: healthy.
- PostgreSQL: healthy.
- End-to-end SSE request: PASS.
- RAG retrieved `upload_limits`, version 2.
- Correct answer: 1024 MiB (1 GiB).
- SSE stream completed successfully in 3176 ms.
- Load test: 13/13 successful requests.
- Lost write response recovery: verified in eval-17.
- Expiration of superseded ticket proposal: verified in eval-18.

### Release candidate

Deployed Agent API image:

`nimbusdesk-hw3-agent-api:hw3-rc-0.2.0`

Image ID:

`sha256:1b32b5049231d8817e0387d1f925e14f60727512aab4e4d0a7f22b950181742d`

The running Agent API container image ID was verified to match this RC image.

The active application configuration reports `baseline-0.1.0`. This is the configuration version, not the Docker image tag.

The baseline Agent API image and previous RC image were retained for rollback.

### Evaluation artifacts

Official evaluation report:

`reports/eval/official-eval-20261215T015030.md`

Official evaluation JSON:

`reports/eval/official-eval-20261215T015030.json`

Load test report:

`reports/load/load-20261214T203803Z.md`

Load test JSON:

`reports/load/load-20261214T203803Z.json`

OpenTelemetry trace:

`artifacts/traces/chat-tool-d9199c688693972e69241f7b571897f8.json`

### Database backup

Backup file:

`reports/release/db-backups/nimbus-main-20261214T223044Z.dump`

SHA256:

`a761e3c18d8d5e8b3460719b3b0a9b3bdfde8c58a52c4a310af85c568cacc9af`

The backup archive was verified using `pg_restore --list`.

The backup file is retained in the maintainer's local workspace and is intentionally excluded from the public Git repository.

### Rollback

Rollback instructions:

`reports/release/ROLLBACK.md`

The baseline image and previous RC image are preserved. The database backup is also retained.

The rollback procedure itself has not been tested live.

### Final status

Release candidate `hw3-rc-0.2.0` is deployed locally and passed the documented functional, automated, and end-to-end checks.
