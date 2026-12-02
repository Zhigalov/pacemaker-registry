ALTER TABLE pacemakers
    ADD COLUMN merged_into_id BIGINT REFERENCES pacemakers(id),
    ADD CONSTRAINT pacemakers_merge_target_check
        CHECK (merged_into_id IS NULL OR (merged_into_id <> id AND account_id IS NULL));
