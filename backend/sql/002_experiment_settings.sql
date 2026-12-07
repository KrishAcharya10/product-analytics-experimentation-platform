-- 002: per-experiment metric window. Metrics are measured from each unit's first
-- exposure until min(first exposure + metric_window_days, experiment end), so every
-- unit is observed for a comparable period regardless of when it entered.
ALTER TABLE exp.experiments ADD COLUMN IF NOT EXISTS metric_window_days INT NOT NULL DEFAULT 14;
ALTER TABLE exp.experiments ADD COLUMN IF NOT EXISTS expected_daily_units DOUBLE PRECISION;
