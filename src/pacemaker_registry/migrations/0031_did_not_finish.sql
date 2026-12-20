SET LOCAL lock_timeout = '5s';

ALTER TABLE race_results
    ADD COLUMN is_dnf BOOLEAN NOT NULL DEFAULT false,
    ALTER COLUMN chip_time DROP NOT NULL,
    ADD CONSTRAINT race_results_finish CHECK (
        (NOT is_dnf AND chip_time IS NOT NULL)
        OR (is_dnf AND chip_time IS NULL AND pace = '' AND checkpoints = '[]'::jsonb)
    );
