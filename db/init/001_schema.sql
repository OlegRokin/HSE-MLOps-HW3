CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS identities (
    user_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'operator'))
);

CREATE TABLE IF NOT EXISTS accounts (
    tenant_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    region TEXT NOT NULL,
    storage_used_gib DOUBLE PRECISION NOT NULL,
    storage_limit_gib DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS service_statuses (
    service_id TEXT NOT NULL,
    region TEXT NOT NULL,
    status TEXT NOT NULL,
    incident_id TEXT,
    description TEXT NOT NULL,
    PRIMARY KEY (service_id, region)
);

CREATE TABLE IF NOT EXISTS ticket_proposals (
    proposal_id UUID PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES identities(user_id),
    tenant_id TEXT NOT NULL,
    conversation_id UUID,
    service_id TEXT NOT NULL CHECK (service_id IN ('upload', 'auth', 'search')),
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('P1', 'P2', 'P3', 'P4')),
    payload_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'consumed', 'expired')),
    confirmation_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ticket_proposals_owner_idx ON ticket_proposals(user_id, status);
CREATE INDEX IF NOT EXISTS ticket_proposals_conversation_idx ON ticket_proposals(user_id, conversation_id, status);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES identities(user_id),
    tenant_id TEXT NOT NULL,
    service_id TEXT NOT NULL CHECK (service_id IN ('upload', 'auth', 'search')),
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL CHECK (priority IN ('P1', 'P2', 'P3', 'P4')),
    status TEXT NOT NULL,
    idempotency_key TEXT,
    payload_hash TEXT,
    confirmation_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS tickets_tenant_idx ON tickets(tenant_id);

CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    title TEXT NOT NULL,
    scope TEXT NOT NULL CHECK (scope IN ('public', 'tenant', 'operator')),
    tenant_id TEXT,
    status TEXT NOT NULL,
    source_kind TEXT,
    PRIMARY KEY (document_id, version)
);

CREATE TABLE IF NOT EXISTS document_chunks (
    document_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    chunk_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding VECTOR(384),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (document_id, version, chunk_id),
    FOREIGN KEY (document_id, version) REFERENCES documents(document_id, version) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS document_chunks_doc_version_idx ON document_chunks(document_id, version);

CREATE TABLE IF NOT EXISTS memories (
    memory_id UUID NOT NULL,
    user_id TEXT NOT NULL REFERENCES identities(user_id),
    version INTEGER NOT NULL,
    fact TEXT NOT NULL,
    embedding VECTOR(384),
    is_deleted BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (memory_id, version)
);
CREATE INDEX IF NOT EXISTS memories_owner_idx ON memories(user_id, is_deleted);

CREATE TABLE IF NOT EXISTS conversations (
    conversation_id UUID PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES identities(user_id),
    tenant_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    active_request_id UUID
);

CREATE TABLE IF NOT EXISTS messages (
    message_id UUID PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES conversations(conversation_id),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'tool')),
    content TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'completed', 'failed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_conversation_idx ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS request_runs (
    request_id UUID PRIMARY KEY,
    conversation_id UUID REFERENCES conversations(conversation_id),
    user_id TEXT NOT NULL REFERENCES identities(user_id),
    config_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'cancelled', 'failed', 'limit_reached')),
    idempotency_key TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    error_type TEXT
);
