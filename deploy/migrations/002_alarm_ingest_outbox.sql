-- T2-05: preserve lifecycle events until the Redis alarm commit advances.
CREATE TABLE IF NOT EXISTS alarm_ingest_outbox (
  source_id   text PRIMARY KEY,
  source_ms   bigint NOT NULL,
  source_seq  bigint NOT NULL,
  result      jsonb NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_alarm_ingest_outbox_cursor
  ON alarm_ingest_outbox(source_ms, source_seq);
