-- Each running line has an isolated domain store. Ended lines are immutable,
-- except for their display name and archive flag. A slot can then be reused.
CREATE TABLE line_slot (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    id TEXT NOT NULL UNIQUE, name TEXT, created REAL NOT NULL, legacy INTEGER NOT NULL,
    detached INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1
);
INSERT INTO line_slot(singleton,id,created,legacy)
    SELECT 1,'L-'||lower(hex(randomblob(12))),committee_now(),
           EXISTS(SELECT 1 FROM messages) OR EXISTS(SELECT 1 FROM timeline);
-- Old one-seat unbind clients may revoke, but cannot replace a participant.
CREATE TRIGGER line_detach AFTER UPDATE OF binding_id ON members
WHEN OLD.binding_id IS NOT NULL AND NEW.binding_id IS NULL BEGIN
    UPDATE line_slot SET detached=1;
END;
CREATE TABLE line_history (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL, ended REAL NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL,
    message_count INTEGER NOT NULL, task_count INTEGER NOT NULL, source TEXT NOT NULL,
    record TEXT NOT NULL
);
-- Keep operational retries separate from the content of a closed line.
CREATE TABLE line_receipts (
    request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL
);
