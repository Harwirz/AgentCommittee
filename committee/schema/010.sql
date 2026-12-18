-- A pending submission has no delivery position. Even a manual inbox read
-- cannot see it. The approval belongs to the message, including a broadcast.
ALTER TABLE project ADD COLUMN approval_mode TEXT NOT NULL DEFAULT 'auto'
    CHECK(approval_mode IN ('auto','manual'));
ALTER TABLE project ADD COLUMN approval_revision INTEGER NOT NULL DEFAULT 0;
CREATE TABLE message_approvals (
    message_id TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    recipients TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','approved','rejected','invalid')),
    decided_at REAL, reason TEXT
);
CREATE INDEX pending_approvals ON message_approvals(state);
CREATE TRIGGER revoke_submissions AFTER UPDATE OF binding_id ON members
WHEN OLD.binding_id IS NOT NULL AND NEW.binding_id IS NOT OLD.binding_id BEGIN
    UPDATE message_approvals SET state='invalid',decided_at=committee_now(),reason='原绑定已解除'
    WHERE state='pending' AND message_id IN (
        SELECT id FROM messages WHERE sender=OLD.id OR audience=OLD.id OR audience='all'
    );
END;
CREATE TRIGGER approval_event AFTER UPDATE OF state ON message_approvals
WHEN OLD.state<>NEW.state BEGIN
    INSERT INTO timeline(at,category,ref,state,note)
    VALUES(NEW.decided_at,'approval',NEW.message_id,NEW.state,NEW.reason);
END;
CREATE TRIGGER approval_mode_event AFTER UPDATE OF approval_mode ON project
WHEN OLD.approval_mode<>NEW.approval_mode BEGIN
    INSERT INTO timeline(at,category,state) VALUES(committee_now(),'approval_mode',NEW.approval_mode);
END;
