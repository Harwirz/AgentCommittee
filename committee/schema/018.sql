-- A chair may suspend an approved route without requiring another pairing.
-- If that native chat explicitly disconnects, no saved switch can recreate it.
ALTER TABLE members ADD COLUMN link_paused INTEGER NOT NULL DEFAULT 0 CHECK(link_paused IN (0,1));
ALTER TABLE members ADD COLUMN link_revision INTEGER NOT NULL DEFAULT 0;
UPDATE members SET link_revision=1 WHERE id IN (SELECT agent_id FROM native_links);
CREATE TRIGGER member_link_started AFTER INSERT ON native_links BEGIN
    UPDATE members SET link_revision=link_revision+1,link_paused=0 WHERE id=NEW.agent_id;
END;
CREATE TRIGGER member_link_ended AFTER DELETE ON native_links BEGIN
    UPDATE members SET link_revision=link_revision+1,link_paused=0 WHERE id=OLD.agent_id;
END;
DROP VIEW ready_delivery;
CREATE VIEW ready_delivery AS SELECT d.* FROM delivery d
    WHERE NOT EXISTS (SELECT 1 FROM members m WHERE m.id=d.recipient AND m.link_paused=1)
    AND NOT EXISTS (SELECT 1 FROM seat_mail h WHERE h.recipient=d.recipient AND h.message_id=d.message_id)
    AND NOT EXISTS (SELECT 1 FROM seat_terms s WHERE s.member=d.recipient AND s.status!='active'
                     AND s.reminder IS NOT d.message_id)
    AND NOT EXISTS (SELECT 1 FROM message_routes r WHERE r.recipient=d.recipient AND r.message_id=d.message_id
                     AND r.stale=1);

-- An unsent letter addressed to a previous head awaits a human decision,
-- but cannot have triggered work. It must not stall unrelated personal mail.
CREATE VIEW receipt_barriers AS SELECT d.* FROM delivery d
    WHERE d.state IN ('claimed','delivering','uncertain') AND (
        d.state<>'uncertain' OR d.notified_at IS NOT NULL OR d.claimed_at IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM message_routes r
            WHERE r.recipient=d.recipient AND r.message_id=d.message_id AND r.stale=1
        )
    );
