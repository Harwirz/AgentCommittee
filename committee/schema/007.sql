-- Reconnecting to a different chat always requires a new binding generation.
ALTER TABLE members ADD COLUMN target_hash TEXT;
UPDATE members SET target_hash=(SELECT target_hash FROM native_links WHERE agent_id=members.id);
CREATE TABLE link_requests (
    id TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL,
    owner TEXT NOT NULL UNIQUE, addresses BLOB NOT NULL
);
