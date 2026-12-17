-- Browser private keys never leave IndexedDB. Rows are scoped to one leader and origin.
CREATE TABLE browser_keys (
    id TEXT PRIMARY KEY, public_key BLOB NOT NULL, enrolled REAL NOT NULL, expires REAL NOT NULL
);
