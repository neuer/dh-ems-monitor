-- Issue #62: WebSocket fan-out for API-side mutations, written inside the
-- business transaction instead of best-effort published after commit.
CREATE TABLE IF NOT EXISTS ws_event_outbox (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_id    uuid NOT NULL DEFAULT gen_random_uuid(),
  channel     text NOT NULL,
  payload     text NOT NULL,
  attempt     smallint NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error  text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_ws_event_outbox_channel CHECK (
    channel IN ('overview', 'alarms', 'system')
    OR channel LIKE 'device:%'
  ),
  CONSTRAINT ck_ws_event_outbox_payload CHECK (
    octet_length(payload) BETWEEN 2 AND 1048576
  ),
  CONSTRAINT ck_ws_event_outbox_attempt CHECK (attempt >= 0)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_ws_event_outbox_event_id
  ON ws_event_outbox(event_id);

-- The publisher claims by due time; poison rows sort last because their
-- backoff pushes next_attempt_at out.
CREATE INDEX IF NOT EXISTS idx_ws_event_outbox_due
  ON ws_event_outbox(next_attempt_at, id);
