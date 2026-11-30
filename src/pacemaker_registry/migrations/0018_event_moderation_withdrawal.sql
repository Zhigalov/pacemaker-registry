ALTER TABLE event_moderation
    ADD COLUMN withdrawn_at TIMESTAMPTZ CHECK (withdrawn_at IS NULL OR decided_at IS NULL);

DROP INDEX event_moderation_pending_idx;
CREATE UNIQUE INDEX event_moderation_pending_idx ON event_moderation (event_id)
    WHERE decided_at IS NULL AND withdrawn_at IS NULL;
