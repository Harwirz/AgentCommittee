-- The preference belongs to this binding. Activity expires and is discarded on restart.
ALTER TABLE native_links ADD COLUMN turn_mode TEXT NOT NULL DEFAULT 'queue'
    CHECK(turn_mode IN ('queue','work','quick'));
ALTER TABLE native_links ADD COLUMN turn_key TEXT;
ALTER TABLE native_links ADD COLUMN turn_epoch INTEGER;
ALTER TABLE native_links ADD COLUMN turn_until REAL;
ALTER TABLE native_links ADD COLUMN hook_seen REAL;
