BEGIN;

UPDATE app_settings
SET value = jsonb_set(value, '{trusted_proxies}', '[]'::jsonb, true)
WHERE key = 'ems'
  AND jsonb_typeof(value) = 'object'
  AND NOT (value ? 'trusted_proxies');

UPDATE app_settings
SET value = jsonb_set(value, '{base_url}', '""'::jsonb, true)
WHERE key = 'ems'
  AND jsonb_typeof(value) = 'object'
  AND value ->> 'base_url' = 'http://EMS_IP:PORT';

CREATE INDEX IF NOT EXISTS idx_audit_username_time
  ON audit_logs(lower(username), created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_audit_action_time
  ON audit_logs(action, created_at DESC, id DESC);

COMMIT;
