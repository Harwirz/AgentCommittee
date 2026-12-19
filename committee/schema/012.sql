-- Keep the user's per-line choice. Active receivers now live only for the
-- lifetime of their native notification stream. No timers survive a restart.
ALTER TABLE native_links ADD COLUMN during_turn INTEGER NOT NULL DEFAULT 1
    CHECK(during_turn IN (0,1));
UPDATE native_links SET during_turn=(turn_mode<>'queue');
ALTER TABLE native_links DROP COLUMN turn_mode;
ALTER TABLE native_links DROP COLUMN turn_key;
ALTER TABLE native_links DROP COLUMN turn_epoch;
ALTER TABLE native_links DROP COLUMN turn_until;
ALTER TABLE native_links DROP COLUMN hook_seen;
