-- T2-04: preserve the exact DB write result until the Redis commit advances.
CREATE TABLE IF NOT EXISTS realtime_ingest_outbox (
  source_id   text PRIMARY KEY,
  source_ms   bigint NOT NULL,
  source_seq  bigint NOT NULL,
  result      jsonb NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_realtime_ingest_outbox_cursor
  ON realtime_ingest_outbox(source_ms, source_seq);
