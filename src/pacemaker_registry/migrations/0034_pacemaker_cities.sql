SET LOCAL lock_timeout = '5s';

-- A correction to the first draft may adjust its default, never a user's edit.
ALTER TABLE pacemakers ADD COLUMN city_source_event_id BIGINT REFERENCES events(id) ON DELETE SET NULL;

-- Count a start once, even across distance cards or duplicate results.
CREATE TEMP TABLE pacemaker_city_defaults ON COMMIT DROP AS
WITH starts AS (
    SELECT r.pacemaker_id, e.source_event_id,
           btrim(regexp_replace(e.city, '[[:space:]]+', ' ', 'g')) AS city
    FROM race_results r
    JOIN events e ON e.id = r.event_id
    JOIN pacemakers p ON p.id = r.pacemaker_id
    WHERE p.merged_into_id IS NULL AND p.city_id IS NULL
      AND e.status = 'available' AND r.status = 'available'
), counts AS (
    SELECT pacemaker_id, replace(lower(city), 'ё', 'е') AS city_key,
           min(city) AS city, count(DISTINCT source_event_id) AS starts_count
    FROM starts
    WHERE char_length(city) BETWEEN 1 AND 120
    GROUP BY pacemaker_id, replace(lower(city), 'ё', 'е')
), ranked AS (
    SELECT *, rank() OVER (PARTITION BY pacemaker_id ORDER BY starts_count DESC) AS place
    FROM counts
)
SELECT pacemaker_id, min(city_key) AS city_key, min(city) AS city
FROM ranked WHERE place = 1
GROUP BY pacemaker_id HAVING count(*) = 1;

INSERT INTO cities (name, normalized_name)
SELECT min(city), city_key FROM pacemaker_city_defaults GROUP BY city_key
ON CONFLICT (normalized_name) DO NOTHING;

UPDATE pacemakers p
SET city_id = c.id, profile_version = p.profile_version + 1
FROM pacemaker_city_defaults d JOIN cities c ON c.normalized_name = d.city_key
WHERE p.id = d.pacemaker_id AND p.city_id IS NULL AND p.merged_into_id IS NULL;
