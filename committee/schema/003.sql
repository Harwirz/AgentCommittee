-- A requeued delivery must still be visible to a consumer holding an older cursor.
ALTER TABLE project ADD COLUMN queue_head INTEGER NOT NULL DEFAULT 0;
ALTER TABLE delivery ADD COLUMN position INTEGER NOT NULL DEFAULT 0;
ALTER TABLE delivery ADD COLUMN notified_at REAL;
UPDATE project SET queue_head=(SELECT COALESCE(MAX(seq),0) FROM messages);
UPDATE delivery SET position=(SELECT seq FROM messages WHERE id=message_id);
CREATE INDEX receipt_cursor ON delivery(recipient,position);
ALTER TABLE messages ADD COLUMN sender_generation INTEGER;
CREATE TABLE probes (
    agent_id TEXT NOT NULL REFERENCES members(id), generation INTEGER NOT NULL,
    tx TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE REFERENCES messages(id), started_at REAL NOT NULL,
    PRIMARY KEY(agent_id,generation)
);
