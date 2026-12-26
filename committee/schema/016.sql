-- Static members are templates. Approved additional members live in this line only.
ALTER TABLE line_slot ADD COLUMN join_revision INTEGER NOT NULL DEFAULT 1;
CREATE TRIGGER join_context AFTER UPDATE OF name,workspace ON line_slot
WHEN OLD.name IS NOT NEW.name OR OLD.workspace IS NOT NEW.workspace BEGIN
    UPDATE line_slot SET join_revision=join_revision+1;
END;
ALTER TABLE members ADD COLUMN dynamic INTEGER NOT NULL DEFAULT 0 CHECK(dynamic IN (0,1));
ALTER TABLE members ADD COLUMN member_no INTEGER CHECK(member_no>0);
ALTER TABLE members ADD COLUMN alias TEXT NOT NULL DEFAULT '';
ALTER TABLE members ADD COLUMN alias_key TEXT;
ALTER TABLE members ADD COLUMN profile_revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE members ADD COLUMN prefer_direct INTEGER CHECK(prefer_direct IN (0,1));
ALTER TABLE members ADD COLUMN wake_enabled INTEGER CHECK(wake_enabled IN (0,1));
CREATE UNIQUE INDEX member_numbers ON members(adapter,member_no) WHERE member_no IS NOT NULL;
CREATE UNIQUE INDEX member_aliases ON members(adapter,alias_key) WHERE alias_key IS NOT NULL;
UPDATE members SET prefer_direct=(SELECT during_turn FROM native_links WHERE agent_id=members.id),
    wake_enabled=(SELECT auto FROM native_links WHERE agent_id=members.id);
CREATE TABLE committee_groups (
    group_id TEXT PRIMARY KEY CHECK(group_id IN ('codex','antigravity')),
    head_id TEXT UNIQUE REFERENCES members(id) ON UPDATE CASCADE,
    head_revision INTEGER NOT NULL DEFAULT 0,
    next_no INTEGER NOT NULL DEFAULT 1
);
-- Retain old identity numbers even while their physical slot is unoccupied.
CREATE TABLE member_terms (
    member TEXT NOT NULL REFERENCES members(id) ON UPDATE CASCADE ON DELETE CASCADE,
    generation INTEGER NOT NULL, member_no INTEGER NOT NULL, alias TEXT NOT NULL,
    PRIMARY KEY(member,generation)
);
-- A route records the actual party selected at send time, before any approval.
-- A non-null role revision means the route specifically depended on that office.
CREATE TABLE message_routes (
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    recipient TEXT NOT NULL, scope TEXT NOT NULL,
    sender_no INTEGER, sender_label TEXT, sender_head INTEGER,
    recipient_no INTEGER, recipient_label TEXT, recipient_head INTEGER,
    codex_revision INTEGER, antigravity_revision INTEGER,
    stale INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(message_id,recipient)
);
CREATE INDEX route_recipient ON message_routes(recipient,message_id);
CREATE INDEX route_scope ON message_routes(scope,message_id);
CREATE INDEX group_events ON seat_events(member,n);
CREATE INDEX wake_line_time ON native_wakes(notified);
CREATE UNIQUE INDEX member_addresses ON members(target_hash) WHERE target_hash IS NOT NULL;
DROP TRIGGER revoke_submissions;
CREATE TRIGGER revoke_submissions AFTER UPDATE OF binding_id ON members
WHEN OLD.binding_id IS NOT NULL AND NEW.binding_id IS NOT OLD.binding_id BEGIN
    UPDATE message_approvals SET state='invalid',decided_at=committee_now(),reason='原绑定已解除'
    WHERE state='pending' AND message_id IN (
        SELECT id FROM messages WHERE sender=OLD.id OR audience=OLD.id
        UNION SELECT message_id FROM message_routes WHERE recipient=OLD.id
    );
END;
DROP TRIGGER line_detach;
CREATE TRIGGER line_detach AFTER UPDATE OF binding_id ON members
WHEN OLD.binding_id IS NOT NULL AND NEW.binding_id IS NULL
 AND NOT EXISTS(SELECT 1 FROM members WHERE dynamic=1)
 AND NOT EXISTS(SELECT 1 FROM seat_terms WHERE member=OLD.id AND status='vacant') BEGIN
    UPDATE line_slot SET detached=1;
END;
DROP VIEW ready_delivery;
CREATE VIEW ready_delivery AS SELECT d.* FROM delivery d
    WHERE NOT EXISTS (SELECT 1 FROM seat_mail h WHERE h.recipient=d.recipient AND h.message_id=d.message_id)
    AND NOT EXISTS (SELECT 1 FROM seat_terms s WHERE s.member=d.recipient AND s.status!='active'
                     AND s.reminder IS NOT d.message_id)
    AND NOT EXISTS (SELECT 1 FROM message_routes r WHERE r.recipient=d.recipient AND r.message_id=d.message_id
                     AND r.stale=1);
