CREATE TABLE event_moderation (
    id BIGSERIAL PRIMARY KEY,
    event_id BIGINT NOT NULL REFERENCES events(id),
    submitted_by BIGINT REFERENCES accounts(id) ON DELETE SET NULL,
    submitted_by_login TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    telegram_sent_at TIMESTAMPTZ,
    decided_at TIMESTAMPTZ,
    decided_by BIGINT REFERENCES accounts(id) ON DELETE SET NULL,
    decided_by_login TEXT,
    approved BOOLEAN,
    reason TEXT CHECK (char_length(reason) BETWEEN 1 AND 2000),
    CHECK (
        (decided_at IS NULL AND approved IS NULL AND reason IS NULL AND decided_by_login IS NULL)
        OR (decided_at IS NOT NULL AND approved IS NOT NULL AND decided_by_login IS NOT NULL
            AND (approved OR reason IS NOT NULL))
    )
);

CREATE UNIQUE INDEX event_moderation_pending_idx ON event_moderation (event_id)
    WHERE decided_at IS NULL;
CREATE INDEX event_moderation_event_idx ON event_moderation (event_id, id DESC);

CREATE TABLE event_moderation_images (
    request_id BIGINT NOT NULL REFERENCES event_moderation(id) ON DELETE CASCADE,
    position SMALLINT NOT NULL CHECK (position BETWEEN 1 AND 5),
    image BYTEA NOT NULL CHECK (octet_length(image) BETWEEN 1 AND 430080),
    PRIMARY KEY (request_id, position)
);
