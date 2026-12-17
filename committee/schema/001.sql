-- Exactly one project per database. No native chat or client configuration tables.
CREATE TABLE project (
    id TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE members (
    id TEXT PRIMARY KEY, adapter TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0, binding_id TEXT UNIQUE,
    code_hash TEXT UNIQUE, code_until REAL,
    ticket_hash TEXT UNIQUE, ticket_until REAL, ticket_epoch INTEGER,
    last_seen REAL,
    control TEXT NOT NULL DEFAULT 'team' CHECK(control IN ('team','holding','held')),
    epoch INTEGER NOT NULL DEFAULT 0, held_at REAL, holder TEXT, resume_requested INTEGER NOT NULL DEFAULT 0,
    busy INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, sent_at REAL NOT NULL,
    sender TEXT NOT NULL, audience TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL,
    reply_to TEXT REFERENCES messages(id), task_id TEXT, version INTEGER, expires REAL
);
CREATE TABLE delivery (
    message_id TEXT NOT NULL REFERENCES messages(id), recipient TEXT NOT NULL REFERENCES members(id),
    state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN
        ('queued','delivering','claimed','acked','uncertain','invalid')),
    generation INTEGER, epoch INTEGER, claimed_at REAL, acked_at REAL, note TEXT,
    PRIMARY KEY(message_id, recipient)
);
CREATE INDEX inbox ON delivery(recipient,state);
CREATE TABLE requests (
    principal TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL,
    PRIMARY KEY(principal,request_id)
);
