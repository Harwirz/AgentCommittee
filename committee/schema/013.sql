-- Local preparation metadata is never used as proof of a chat's identity.
ALTER TABLE line_slot ADD COLUMN workspace TEXT;
ALTER TABLE line_slot ADD COLUMN prefer_direct INTEGER NOT NULL DEFAULT 1;
UPDATE line_slot SET prefer_direct=COALESCE((
    SELECT during_turn FROM native_links n JOIN members m ON n.agent_id=m.id
    WHERE m.adapter='codex' LIMIT 1),1);
