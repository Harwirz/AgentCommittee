-- A link is separate from manual single-use entry tickets.
CREATE TABLE native_links (
    agent_id TEXT PRIMARY KEY REFERENCES members(id) ON UPDATE CASCADE,
    binding_id TEXT NOT NULL UNIQUE REFERENCES members(binding_id) ON DELETE CASCADE,
    generation INTEGER NOT NULL, target_hash TEXT NOT NULL UNIQUE, sealed_target BLOB NOT NULL,
    linked_at REAL NOT NULL, verified_at REAL, synced_epoch INTEGER NOT NULL,
    after_position INTEGER NOT NULL, auto INTEGER NOT NULL DEFAULT 0,
    last_wake REAL, status TEXT
);
CREATE TABLE native_wakes (
    message_id TEXT NOT NULL, recipient TEXT NOT NULL, position INTEGER NOT NULL,
    notified REAL NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (message_id,recipient,position),
    FOREIGN KEY (message_id,recipient) REFERENCES delivery(message_id,recipient)
);
CREATE INDEX recent_wakes ON native_wakes(recipient,notified);
