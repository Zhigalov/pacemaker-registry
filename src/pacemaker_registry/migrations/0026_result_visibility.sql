SET LOCAL lock_timeout = '5s';

ALTER TABLE events ADD COLUMN hidden_reason TEXT,
    ADD CONSTRAINT event_visibility_reason CHECK (
        (status = 'hidden') = (hidden_reason IS NOT NULL)
        AND (hidden_reason IS NULL OR char_length(btrim(hidden_reason)) BETWEEN 1 AND 500)
    );

ALTER TABLE race_results ADD COLUMN status TEXT NOT NULL DEFAULT 'available'
    CHECK (status IN ('available', 'hidden')),
    ADD COLUMN hidden_reason TEXT,
    ADD CONSTRAINT result_visibility_reason CHECK (
        (status = 'hidden') = (hidden_reason IS NOT NULL)
        AND (hidden_reason IS NULL OR char_length(btrim(hidden_reason)) BETWEEN 1 AND 500)
    );

CREATE TABLE visibility_changes (
    id BIGSERIAL PRIMARY KEY,
    event_id BIGINT,
    result_id BIGINT,
    admin_account_id BIGINT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    hidden_reason TEXT,
    CHECK (num_nonnulls(event_id, result_id) = 1)
);
