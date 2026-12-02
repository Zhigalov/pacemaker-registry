CREATE TABLE pacemaker_name_rules (
    id BIGSERIAL PRIMARY KEY,
    variant TEXT NOT NULL CHECK (btrim(variant) <> ''),
    surname TEXT NOT NULL DEFAULT '',
    canonical TEXT NOT NULL CHECK (btrim(canonical) <> ''),
    UNIQUE (variant, surname)
);

INSERT INTO pacemaker_name_rules (variant, canonical) VALUES ('катрин', 'Екатерина');

ALTER TABLE pacemakers
    ADD COLUMN normalized_last_name TEXT,
    ADD COLUMN normalized_first_name TEXT;
