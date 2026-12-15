from pathlib import Path


def test_sql_schema_contains_required_vector_and_state_tables():
    sql = (Path(__file__).resolve().parents[1] / "db/init/001_schema.sql").read_text(encoding="utf-8")
    for expected in ("CREATE EXTENSION IF NOT EXISTS vector", "document_chunks", "memories", "conversations", "request_runs", "ticket_proposals", "UNIQUE (user_id, idempotency_key)"):
        assert expected in sql
