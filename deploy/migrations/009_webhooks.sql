-- T5-04: durable Webhook endpoints, exact retry bodies and SSRF policy.
ALTER TABLE webhook_endpoints
  ADD COLUMN IF NOT EXISTS created_by text,
  ADD COLUMN IF NOT EXISTS updated_by text,
  ADD COLUMN IF NOT EXISTS updated_at timestamptz,
  ADD COLUMN IF NOT EXISTS deleted_at timestamptz;

UPDATE webhook_endpoints
SET created_by = COALESCE(created_by, 'system'),
    updated_by = COALESCE(updated_by, 'system'),
    updated_at = COALESCE(updated_at, created_at);

ALTER TABLE webhook_endpoints
  ALTER COLUMN created_by SET NOT NULL,
  ALTER COLUMN updated_by SET NOT NULL,
  ALTER COLUMN updated_at SET DEFAULT now(),
  ALTER COLUMN updated_at SET NOT NULL;

ALTER TABLE webhook_deliveries
  ADD COLUMN IF NOT EXISTS dedupe_key text,
  ADD COLUMN IF NOT EXISTS body text;

UPDATE webhook_deliveries
SET dedupe_key = COALESCE(dedupe_key, 'legacy:' || id::text),
    body = COALESCE(body, '{}'),
    next_attempt_at = CASE
      WHEN status IN ('sent', 'failed') THEN NULL
      ELSE COALESCE(next_attempt_at, now())
    END;

ALTER TABLE webhook_deliveries
  ALTER COLUMN dedupe_key SET NOT NULL,
  ALTER COLUMN body SET NOT NULL,
  ALTER COLUMN next_attempt_at DROP NOT NULL;

UPDATE webhook_deliveries
SET status = 'failed',
    next_attempt_at = NULL,
    error = 'legacy_unmigrated',
    alarm_guid = CASE
      WHEN event = 'test' THEN NULL
      ELSE COALESCE(alarm_guid, 'legacy:' || id::text)
    END
WHERE dedupe_key LIKE 'legacy:%';

DO $migration$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'webhook_deliveries_endpoint_id_fkey'
      AND conrelid = 'webhook_deliveries'::regclass
      AND confdeltype <> 'a'
  ) THEN
    ALTER TABLE webhook_deliveries
      DROP CONSTRAINT webhook_deliveries_endpoint_id_fkey;
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'webhook_deliveries_endpoint_id_fkey'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT webhook_deliveries_endpoint_id_fkey
      FOREIGN KEY (endpoint_id) REFERENCES webhook_endpoints(id);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_endpoint_name'
      AND conrelid = 'webhook_endpoints'::regclass
  ) THEN
    ALTER TABLE webhook_endpoints
      ADD CONSTRAINT ck_webhook_endpoint_name
      CHECK (char_length(name) BETWEEN 1 AND 128);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_endpoint_url'
      AND conrelid = 'webhook_endpoints'::regclass
  ) THEN
    ALTER TABLE webhook_endpoints
      ADD CONSTRAINT ck_webhook_endpoint_url
      CHECK (char_length(url) BETWEEN 1 AND 2048);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_endpoint_fail_count'
      AND conrelid = 'webhook_endpoints'::regclass
  ) THEN
    ALTER TABLE webhook_endpoints
      ADD CONSTRAINT ck_webhook_endpoint_fail_count
      CHECK (fail_count >= 0);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_endpoint_filters'
      AND conrelid = 'webhook_endpoints'::regclass
  ) THEN
    ALTER TABLE webhook_endpoints
      ADD CONSTRAINT ck_webhook_endpoint_filters CHECK (
        cardinality(level_filter) BETWEEN 1 AND 5
        AND level_filter <@ ARRAY[1,2,3,4,5]::smallint[]
        AND cardinality(event_filter) BETWEEN 1 AND 3
        AND event_filter <@ ARRAY[
          'occur','recover','ack'
        ]::text[]
      );
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_deliveries_event'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT ck_webhook_deliveries_event
      CHECK (event IN ('occur','recover','ack','test'));
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_deliveries_status'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT ck_webhook_deliveries_status
      CHECK (status IN ('pending','retrying','sent','failed'));
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_deliveries_attempt'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT ck_webhook_deliveries_attempt
      CHECK (attempt BETWEEN 0 AND 4);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_deliveries_body'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT ck_webhook_deliveries_body
      CHECK (octet_length(body) BETWEEN 2 AND 65536);
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_deliveries_due'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT ck_webhook_deliveries_due CHECK (
        (
          status IN ('pending','retrying')
          AND next_attempt_at IS NOT NULL
        )
        OR (
          status IN ('sent','failed')
          AND next_attempt_at IS NULL
        )
      );
  END IF;
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_webhook_deliveries_alarm'
      AND conrelid = 'webhook_deliveries'::regclass
  ) THEN
    ALTER TABLE webhook_deliveries
      ADD CONSTRAINT ck_webhook_deliveries_alarm CHECK (
        (event = 'test' AND alarm_guid IS NULL)
        OR (event <> 'test' AND alarm_guid IS NOT NULL)
      );
  END IF;
END
$migration$;

CREATE UNIQUE INDEX IF NOT EXISTS ux_webhook_deliveries_dedupe
  ON webhook_deliveries(dedupe_key);

INSERT INTO app_settings(key, value)
VALUES (
  'webhook',
  '{"allowed_cidrs":["10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"],"allowed_ports":[80,443]}'
)
ON CONFLICT (key) DO NOTHING;
