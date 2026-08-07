-- Issue #53: monotonic auth version so disable / role change invalidates
-- already-issued JWTs and already-established WebSocket sessions.
ALTER TABLE users
  ADD COLUMN IF NOT EXISTS auth_version integer NOT NULL DEFAULT 1;

ALTER TABLE users
  DROP CONSTRAINT IF EXISTS ck_users_auth_version;
ALTER TABLE users
  ADD CONSTRAINT ck_users_auth_version CHECK (auth_version >= 1);
