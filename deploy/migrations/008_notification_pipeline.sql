-- T5-03: durable routing, retry payloads and per-channel circuit state.
ALTER TABLE notifications
  ADD COLUMN IF NOT EXISTS dedupe_key text,
  ADD COLUMN IF NOT EXISTS text text;

UPDATE notifications
SET dedupe_key = 'legacy:' || id::text
WHERE dedupe_key IS NULL;

UPDATE notifications
SET text = ''
WHERE text IS NULL;

UPDATE notifications
SET receiver = 'legacy:unknown'
WHERE receiver IS NULL;

ALTER TABLE notifications
  ALTER COLUMN dedupe_key SET NOT NULL,
  ALTER COLUMN receiver SET NOT NULL,
  ALTER COLUMN text SET NOT NULL,
  ALTER COLUMN next_attempt_at DROP NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS ux_notifications_dedupe
  ON notifications(dedupe_key);

DO $migration$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notifications_kind'
      AND conrelid = 'notifications'::regclass
  ) THEN
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notifications_kind
      CHECK (
        kind IN (
          'alarm', 'remind', 'recover',
          'storm_summary', 'selfmon', 'test'
        )
      );
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notifications_channel'
      AND conrelid = 'notifications'::regclass
  ) THEN
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notifications_channel
      CHECK (channel IN ('voice', 'sms', 'wecom', 'email'));
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notifications_status'
      AND conrelid = 'notifications'::regclass
  ) THEN
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notifications_status
      CHECK (
        status IN (
          'pending', 'retrying', 'sent', 'failed', 'cancelled'
        )
      );
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notifications_attempt'
      AND conrelid = 'notifications'::regclass
  ) THEN
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notifications_attempt
      CHECK (attempt >= 0);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notifications_text'
      AND conrelid = 'notifications'::regclass
  ) THEN
    ALTER TABLE notifications
      ADD CONSTRAINT ck_notifications_text
      CHECK (char_length(text) <= 4096);
  END IF;
END
$migration$;

CREATE TABLE IF NOT EXISTS notification_channel_state (
  channel              text PRIMARY KEY,
  consecutive_failures integer NOT NULL DEFAULT 0
    CHECK (consecutive_failures >= 0),
  circuit_open_until   timestamptz,
  updated_at           timestamptz NOT NULL DEFAULT now(),
  CHECK (channel IN ('voice', 'sms', 'wecom', 'email'))
);
