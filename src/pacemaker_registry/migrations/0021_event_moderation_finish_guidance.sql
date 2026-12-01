ALTER TABLE event_moderation
    ADD COLUMN finish_guidance TEXT NOT NULL DEFAULT '' CHECK (char_length(finish_guidance) <= 4000);
