SET LOCAL lock_timeout = '5s';

ALTER TABLE events ADD COLUMN distance_km NUMERIC(8, 3) CHECK (distance_km > 0);
ALTER TABLE events DROP CONSTRAINT events_source_event_id_key,
    ADD CONSTRAINT events_source_distance_unique UNIQUE NULLS NOT DISTINCT (source_event_id, distance_km),
    ADD CONSTRAINT events_id_distance_unique UNIQUE (id, distance_km);

-- Keep the existing event ID for the first distance added to each event.
CREATE TEMP TABLE event_distance_map ON COMMIT DROP AS
WITH first_results AS (
    SELECT DISTINCT ON (event_id, distance_km) event_id, distance_km, created_at, id
    FROM race_results
    ORDER BY event_id, distance_km, created_at, id
)
SELECT event_id, distance_km,
       CASE WHEN row_number() OVER (PARTITION BY event_id ORDER BY created_at, id) = 1
            THEN event_id ELSE nextval(pg_get_serial_sequence('events', 'id')) END AS new_id
FROM first_results;

UPDATE events e SET distance_km = d.distance_km
FROM event_distance_map d WHERE e.id = d.event_id AND d.new_id = e.id;

INSERT INTO events (id, source_event_id, name, distance_km, target_time_type, created_at,
                    rating_config, pace_rating_config, captain_account_id, splits_enabled, status, held_on, city)
SELECT d.new_id, e.source_event_id, e.name, d.distance_km, e.target_time_type, e.created_at,
       e.rating_config, e.pace_rating_config, e.captain_account_id, e.splits_enabled, e.status, e.held_on, e.city
FROM event_distance_map d JOIN events e ON e.id = d.event_id
WHERE d.new_id <> d.event_id;

-- Keep review counts and existing comment links. If a pacesetter ran more than
-- one distance, prefer the original card, then the earliest run on that event.
ALTER TABLE pacemaker_reviews ADD COLUMN legacy_event_id BIGINT;
UPDATE pacemaker_reviews SET legacy_event_id = event_id
WHERE account_id IS NOT NULL AND event_id IS NOT NULL;

WITH review_distances AS (
    SELECT DISTINCT ON (r.pacemaker_id, r.event_id, r.author_key)
           r.pacemaker_id, r.event_id, r.author_key, d.new_id
    FROM pacemaker_reviews r
    JOIN race_results rr ON rr.pacemaker_id = r.pacemaker_id AND rr.event_id = r.event_id
    JOIN event_distance_map d ON d.event_id = rr.event_id AND d.distance_km = rr.distance_km
    ORDER BY r.pacemaker_id, r.event_id, r.author_key, (d.new_id = r.event_id) DESC, rr.created_at, rr.id
)
UPDATE pacemaker_reviews r SET event_id = d.new_id
FROM review_distances d
WHERE r.pacemaker_id = d.pacemaker_id AND r.event_id = d.event_id
  AND r.author_key = d.author_key AND d.new_id <> d.event_id;

UPDATE race_results r SET event_id = d.new_id
FROM event_distance_map d
WHERE r.event_id = d.event_id AND r.distance_km = d.distance_km AND d.new_id <> d.event_id;

ALTER TABLE race_results ADD CONSTRAINT race_results_event_distance_fk
    FOREIGN KEY (event_id, distance_km) REFERENCES events (id, distance_km);

-- A split draft or pending distance needs its own moderation materials.
-- Keep completed history on the original card.
CREATE TEMP TABLE event_distance_moderation ON COMMIT DROP AS
SELECT d.new_id AS event_id, m.id AS original_id,
       nextval(pg_get_serial_sequence('event_moderation', 'id')) AS new_id
FROM event_distance_map d JOIN events e ON e.id = d.new_id
CROSS JOIN LATERAL (
    SELECT id FROM event_moderation
    WHERE event_id = d.event_id ORDER BY id DESC LIMIT 1
) m
WHERE d.new_id <> d.event_id AND e.status IN ('draft', 'pending_review');

INSERT INTO event_moderation (
    id, event_id, submitted_by, submitted_by_login, created_at, decided_at, decided_by,
    decided_by_login, approved, reason, body, withdrawn_at, finish_guidance
)
SELECT d.new_id, d.event_id, m.submitted_by, m.submitted_by_login, m.created_at, m.decided_at, m.decided_by,
       m.decided_by_login, m.approved, m.reason, m.body, m.withdrawn_at, m.finish_guidance
FROM event_distance_moderation d JOIN event_moderation m ON m.id = d.original_id;

INSERT INTO event_moderation_images (request_id, position, image)
SELECT d.new_id, i.position, i.image
FROM event_distance_moderation d JOIN event_moderation_images i ON i.request_id = d.original_id;
