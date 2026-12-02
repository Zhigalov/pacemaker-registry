SET LOCAL lock_timeout = '5s';

ALTER TABLE race_results ADD COLUMN ideal_finish_time text
    CHECK (ideal_finish_time ~ '^[0-9]{1,2}:[0-5][0-9](:[0-5][0-9])?$');
