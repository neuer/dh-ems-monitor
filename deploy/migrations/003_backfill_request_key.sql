ALTER TABLE backfill_jobs
  ADD COLUMN IF NOT EXISTS request_key text;

CREATE UNIQUE INDEX IF NOT EXISTS ux_backfill_request_slice
  ON backfill_jobs(request_key, kind, window_start, window_end)
  WHERE request_key IS NOT NULL;
