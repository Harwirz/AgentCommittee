-- A compact, ordered index for the leader. Original messages, reviews and
-- versioned instructions stay in their own tables. Never record request bodies.
CREATE TABLE timeline (
    n INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, category TEXT NOT NULL,
    ref TEXT, member TEXT, version INTEGER, state TEXT, note TEXT,
    legacy INTEGER NOT NULL DEFAULT 0
);

-- Recover only timestamps that were actually retained. Old, overwritten
-- transitions cannot be reconstructed. A migration observation is not a receipt.
INSERT INTO timeline(at,category,ref,member,version,state,note,legacy)
SELECT at,category,ref,member,version,state,note,legacy FROM (
    SELECT sent_at at,'message' category,id ref,NULL member,NULL version,NULL state,NULL note,1 legacy,seq ord FROM messages
    UNION ALL SELECT notified_at,'receipt',message_id,recipient,NULL,'delivering',NULL,1,rowid FROM delivery WHERE notified_at IS NOT NULL
    UNION ALL SELECT claimed_at,'receipt',message_id,recipient,NULL,'claimed',NULL,1,rowid FROM delivery WHERE claimed_at IS NOT NULL
    UNION ALL SELECT acked_at,'receipt',message_id,recipient,NULL,'acked',NULL,1,rowid FROM delivery WHERE acked_at IS NOT NULL
    UNION ALL SELECT committee_now(),'receipt',message_id,recipient,NULL,state,note,2,rowid FROM delivery WHERE state IN ('invalid','uncertain')
    UNION ALL SELECT changed_at,'control',NULL,agent_id,epoch,action,NULL,1,rowid FROM controls
    UNION ALL SELECT reviewed,'review',id,NULL,NULL,NULL,NULL,1,rowid FROM reviews
    UNION ALL SELECT updated_at,'task',id,NULL,version,state,reason,1,rowid FROM tasks
    UNION ALL SELECT updated_at,'job',id,owner,version,state,ref,1,rowid FROM jobs
    UNION ALL SELECT committee_now(),'dispatch',NULL,NULL,NULL,'pause',NULL,2,0 FROM project WHERE paused=1
) ORDER BY at,ord;

CREATE TRIGGER timeline_message AFTER INSERT ON messages BEGIN
    INSERT INTO timeline(at,category,ref) VALUES(NEW.sent_at,'message',NEW.id);
END;
CREATE TRIGGER timeline_receipt AFTER UPDATE OF state ON delivery WHEN OLD.state<>NEW.state BEGIN
    INSERT INTO timeline(at,category,ref,member,state,note)
    VALUES(committee_now(),'receipt',NEW.message_id,NEW.recipient,NEW.state,NEW.note);
END;
CREATE TRIGGER timeline_review AFTER INSERT ON reviews BEGIN
    INSERT INTO timeline(at,category,ref) VALUES(NEW.reviewed,'review',NEW.id);
END;
CREATE TRIGGER timeline_task AFTER UPDATE OF state,version,reason ON tasks
WHEN OLD.state<>NEW.state OR OLD.version<>NEW.version OR OLD.reason IS NOT NEW.reason BEGIN
    INSERT INTO timeline(at,category,ref,version,state,note)
    VALUES(NEW.updated_at,'task',NEW.id,NEW.version,NEW.state,NEW.reason);
END;
CREATE TRIGGER timeline_control AFTER INSERT ON controls BEGIN
    INSERT INTO timeline(at,category,member,version,state)
    VALUES(NEW.changed_at,'control',NEW.agent_id,NEW.epoch,NEW.action);
END;
CREATE TRIGGER timeline_request AFTER UPDATE OF resume_requested ON members
WHEN NEW.resume_requested=1 AND OLD.resume_requested=0 BEGIN
    INSERT INTO timeline(at,category,member,state) VALUES(committee_now(),'request',NEW.id,'request');
END;
CREATE TRIGGER timeline_dispatch AFTER UPDATE OF paused ON project WHEN OLD.paused<>NEW.paused BEGIN
    INSERT INTO timeline(at,category,state) VALUES(committee_now(),'dispatch',CASE WHEN NEW.paused THEN 'pause' ELSE 'resume' END);
END;
CREATE TRIGGER timeline_job_created AFTER INSERT ON jobs BEGIN
    INSERT INTO timeline(at,category,ref,member,version,state,note)
    VALUES(NEW.updated_at,'job',NEW.id,NEW.owner,NEW.version,NEW.state,NEW.ref);
END;
CREATE TRIGGER timeline_job_changed AFTER UPDATE OF state,ref ON jobs
WHEN OLD.state<>NEW.state OR OLD.ref<>NEW.ref BEGIN
    INSERT INTO timeline(at,category,ref,member,version,state,note)
    VALUES(NEW.updated_at,'job',NEW.id,NEW.owner,NEW.version,NEW.state,NEW.ref);
END;
