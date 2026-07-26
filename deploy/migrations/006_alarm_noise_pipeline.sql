-- T5-01: durable debounce/storm state and five-minute summary intents.
CREATE TABLE IF NOT EXISTS storm_summary_outbox (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  window_start   timestamptz NOT NULL,
  window_end     timestamptz NOT NULL,
  first_event_at timestamptz NOT NULL,
  last_event_at  timestamptz NOT NULL,
  alarm_count    integer NOT NULL CHECK (alarm_count > 0),
  level_counts   jsonb NOT NULL,
  device_counts  jsonb NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  routed_at      timestamptz,
  CHECK (window_end > window_start),
  CHECK (last_event_at >= first_event_at)
);

ALTER TABLE alarms
  ADD COLUMN IF NOT EXISTS storm_summary_id bigint
  REFERENCES storm_summary_outbox(id);

CREATE INDEX IF NOT EXISTS idx_alarms_storm_pending ON alarms(created_at)
  WHERE occurred AND storm_merged AND storm_summary_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_storm_summary_pending
  ON storm_summary_outbox(created_at, id)
  WHERE routed_at IS NULL;
