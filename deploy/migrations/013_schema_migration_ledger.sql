CREATE TABLE IF NOT EXISTS schema_migrations (
  version      text PRIMARY KEY,
  checksum     char(64) NOT NULL,
  applied_at   timestamptz NOT NULL DEFAULT now(),
  applied_by   text NOT NULL DEFAULT current_user,
  CONSTRAINT ck_schema_migrations_version
    CHECK (version ~ '^[0-9]{3}_[a-z0-9_]+$'),
  CONSTRAINT ck_schema_migrations_checksum
    CHECK (checksum ~ '^[0-9a-f]{64}$')
);
