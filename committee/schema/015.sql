-- A seat outlives one verified native binding. Legacy unbind still detaches.
CREATE TABLE seat_terms (
    member TEXT PRIMARY KEY REFERENCES members(id) ON UPDATE CASCADE,
    handoff_id TEXT UNIQUE NOT NULL, status TEXT NOT NULL CHECK(status IN ('vacant','waiting','active')),
    cutoff INTEGER NOT NULL, summary TEXT NOT NULL, refs TEXT NOT NULL,
    prepared_at REAL NOT NULL, seen_epoch INTEGER, accepted_at REAL,
    wake_enabled INTEGER NOT NULL DEFAULT 0, prior_wake REAL, reminder TEXT
);
DROP TRIGGER line_detach;
CREATE TRIGGER line_detach AFTER UPDATE OF binding_id ON members
WHEN OLD.binding_id IS NOT NULL AND NEW.binding_id IS NULL AND NOT EXISTS (
    SELECT 1 FROM seat_terms WHERE member=OLD.id AND status='vacant'
) BEGIN
    UPDATE line_slot SET detached=1;
END;

-- Kept with the line through export and retirement. Never store a route or credential here.
CREATE TABLE seat_events (
    n INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, after_seq INTEGER NOT NULL,
    member TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    previous_generation INTEGER, generation INTEGER, old_suffix TEXT, suffix TEXT,
    reason TEXT, message_id TEXT
);
CREATE TABLE seat_applications (
    n INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, line_id TEXT,
    proposal TEXT NOT NULL, member TEXT NOT NULL, suffix TEXT NOT NULL,
    replacing INTEGER NOT NULL, action TEXT NOT NULL
);
CREATE INDEX seat_line_applications ON seat_applications(line_id,n);
CREATE INDEX seat_application_proposal ON seat_applications(proposal,action);
CREATE TRIGGER seat_expiry BEFORE DELETE ON link_requests
WHEN NOT EXISTS (SELECT 1 FROM seat_applications WHERE proposal=OLD.id AND action!='requested')
BEGIN
    INSERT INTO seat_applications(at,line_id,proposal,member,suffix,replacing,action)
    SELECT committee_now(),line_id,proposal,member,suffix,replacing,'expired'
        FROM seat_applications WHERE proposal=OLD.id AND action='requested';
END;

-- Outstanding work must never move between chats simply because an alias matches.
CREATE TABLE seat_mail (
    message_id TEXT NOT NULL, recipient TEXT NOT NULL,
    PRIMARY KEY(message_id,recipient),
    FOREIGN KEY(message_id,recipient) REFERENCES delivery(message_id,recipient) ON DELETE CASCADE
);
CREATE TRIGGER park_late_delivery AFTER INSERT ON delivery
WHEN EXISTS (
    SELECT 1 FROM seat_terms s JOIN messages m ON m.id=NEW.message_id
    LEFT JOIN messages p ON p.id=m.reply_to
    WHERE s.member=NEW.recipient AND (
        s.status='vacant' OR m.seq<=s.cutoff OR p.seq<=s.cutoff
    )
) BEGIN
    INSERT INTO seat_mail VALUES(NEW.message_id,NEW.recipient);
END;
CREATE TRIGGER drop_stale_transfer AFTER UPDATE OF state ON delivery
WHEN NEW.state!='queued'
BEGIN
    DELETE FROM seat_mail WHERE message_id=NEW.message_id AND recipient=NEW.recipient;
END;
CREATE VIEW ready_delivery AS SELECT d.* FROM delivery d
    WHERE NOT EXISTS (SELECT 1 FROM seat_mail h WHERE h.recipient=d.recipient AND h.message_id=d.message_id)
    AND NOT EXISTS (SELECT 1 FROM seat_terms s WHERE s.member=d.recipient AND s.status!='active'
                     AND s.reminder IS NOT d.message_id);
