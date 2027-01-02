-- NULL uses PaceRatingConfig and marks drafts without an explicit choice.
-- Keep per-event scores, decay, curvature and splits_enabled unchanged.
UPDATE events
SET pace_rating_config = pace_rating_config || '{"tolerance": 5, "checkpoint": 7, "bad": 10}'::jsonb
WHERE pace_rating_config IS NOT NULL
  AND NOT (pace_rating_config @> '{"tolerance": 5, "checkpoint": 7, "bad": 10}'::jsonb);
