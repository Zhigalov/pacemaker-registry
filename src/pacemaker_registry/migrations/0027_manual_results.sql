SET LOCAL lock_timeout = '5s';

ALTER TABLE race_results
    ADD COLUMN is_manual BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN time_source TEXT,
    ADD COLUMN time_confirmed BOOLEAN NOT NULL DEFAULT true,
    ADD CONSTRAINT race_results_manual_source CHECK (
        (is_manual AND time_source IS NOT NULL AND char_length(btrim(time_source)) BETWEEN 1 AND 1000)
        OR (NOT is_manual AND time_source IS NULL AND time_confirmed)
    );
