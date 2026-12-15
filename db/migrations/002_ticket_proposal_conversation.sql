BEGIN;

ALTER TABLE ticket_proposals
    ADD COLUMN IF NOT EXISTS conversation_id UUID;

CREATE INDEX IF NOT EXISTS ticket_proposals_conversation_idx
    ON ticket_proposals(user_id, conversation_id, status);

COMMIT;
