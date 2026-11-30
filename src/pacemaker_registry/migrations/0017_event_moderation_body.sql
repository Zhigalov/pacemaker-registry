ALTER TABLE event_moderation
    ADD COLUMN body TEXT NOT NULL DEFAULT '' CHECK (char_length(body) <= 4000);
