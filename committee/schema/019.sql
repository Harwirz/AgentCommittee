-- A native chat can move between slots and lines. Store only an opaque
-- per-request tag, so a retry cannot create a second write under a new identity.
CREATE TABLE native_write_receipts (
    request_tag TEXT PRIMARY KEY, line_id TEXT NOT NULL, origin TEXT NOT NULL
);
CREATE INDEX native_writes_by_line ON native_write_receipts(line_id);
