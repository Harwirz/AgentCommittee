-- Published versions and reads belong to this line only. Drafts live outside the database.
CREATE TABLE rule_versions (
    version INTEGER PRIMARY KEY, published_at REAL NOT NULL, after_seq INTEGER NOT NULL,
    markdown TEXT NOT NULL, source TEXT NOT NULL, restored_from INTEGER
);
CREATE TABLE rule_reads (
    agent_id TEXT PRIMARY KEY REFERENCES members(id) ON UPDATE CASCADE,
    binding_id TEXT NOT NULL, epoch INTEGER NOT NULL, version INTEGER NOT NULL,
    retrieved_at REAL NOT NULL
);
CREATE TRIGGER forget_rule_read AFTER DELETE ON native_links BEGIN
    DELETE FROM rule_reads WHERE agent_id=OLD.agent_id;
END;
ALTER TABLE messages ADD COLUMN rules_version INTEGER;
CREATE TRIGGER record_rules_version AFTER INSERT ON messages
WHEN EXISTS(SELECT 1 FROM rule_versions)
BEGIN
    UPDATE messages SET rules_version=(SELECT max(version) FROM rule_versions) WHERE id=NEW.id;
END;
