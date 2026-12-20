SET LOCAL lock_timeout = '5s';

ALTER TABLE events ADD COLUMN reports_enabled BOOLEAN NOT NULL DEFAULT true;

ALTER TABLE race_results ADD COLUMN performance_report TEXT
    CHECK (char_length(btrim(performance_report)) BETWEEN 1 AND 2000);
