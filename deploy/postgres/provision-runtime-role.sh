#!/bin/sh
set -eu

BACKUP_DB_HOST=${BACKUP_DB_HOST:-timescaledb}
BACKUP_DB_PORT=${BACKUP_DB_PORT:-5432}
BACKUP_DB_NAME=${BACKUP_DB_NAME:-dcm}
BACKUP_DB_USER=${BACKUP_DB_USER:-dcm}
APP_DB_USER=${APP_DB_USER:-dcm_app}
APP_DB_PASSWORD_FILE=${APP_DB_PASSWORD_FILE:-/run/secrets/database_app_password}

case "$APP_DB_USER" in
  "" | [!a-z_]* | *[!a-z0-9_]*)
    echo "APP_DB_USER must be a lowercase PostgreSQL identifier" >&2
    exit 2
    ;;
  *) ;;
esac
if [ "$APP_DB_USER" = "$BACKUP_DB_USER" ]; then
  echo "runtime database role must differ from the owner role" >&2
  exit 2
fi
case "$APP_DB_PASSWORD_FILE" in
  /run/secrets/*) ;;
  *)
    echo "APP_DB_PASSWORD_FILE must be under /run/secrets" >&2
    exit 2
    ;;
esac
if [ ! -r "$APP_DB_PASSWORD_FILE" ]; then
  echo "runtime database password secret is unavailable" >&2
  exit 2
fi

app_db_password=$(cat "$APP_DB_PASSWORD_FILE")
password_length=${#app_db_password}
case "$app_db_password" in
  *[!A-Za-z0-9]* | "")
    echo "runtime database password must be alphanumeric" >&2
    exit 2
    ;;
esac
if [ "$password_length" -lt 32 ] || [ "$password_length" -gt 128 ]; then
  echo "runtime database password length is invalid" >&2
  exit 2
fi

role_plan=$(mktemp)
cleanup_role_plan() {
  rm -f "$role_plan"
}
trap cleanup_role_plan EXIT INT TERM
chmod 600 "$role_plan"
{
  printf "\\set app_password '%s'\n" "$app_db_password"
  cat <<'SQL'
\set ON_ERROR_STOP on
BEGIN;
SELECT pg_advisory_xact_lock(1146309958);
SELECT format('CREATE ROLE %I', :'app_user')
WHERE NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname = :'app_user'
)
\gexec
SELECT NOT EXISTS (
  SELECT 1
  FROM pg_database
  WHERE datname = current_database()
    AND datdba = (SELECT oid FROM pg_roles WHERE rolname = :'app_user')
) AND NOT EXISTS (
  SELECT 1
  FROM pg_namespace
  WHERE nspowner = (SELECT oid FROM pg_roles WHERE rolname = :'app_user')
) AND NOT EXISTS (
  SELECT 1
  FROM pg_class
  WHERE relowner = (SELECT oid FROM pg_roles WHERE rolname = :'app_user')
) AS ownership_safe
\gset
\if :ownership_safe
\else
  \echo 'runtime database role unexpectedly owns database objects'
  \quit 1
\endif
SELECT format('REVOKE %I FROM %I', granted.rolname, :'app_user')
FROM pg_auth_members AS membership
JOIN pg_roles AS granted ON granted.oid = membership.roleid
JOIN pg_roles AS member ON member.oid = membership.member
WHERE member.rolname = :'app_user'
\gexec
ALTER ROLE :"app_user"
  WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
       NOINHERIT NOREPLICATION NOBYPASSRLS
       PASSWORD :'app_password';
REVOKE ALL PRIVILEGES ON DATABASE :"db_name" FROM :"app_user";
REVOKE TEMPORARY ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM :"app_user";
GRANT USAGE ON SCHEMA public TO :"app_user";
REVOKE ALL PRIVILEGES
  ON ALL TABLES IN SCHEMA public FROM :"app_user";
GRANT SELECT, INSERT, UPDATE, DELETE
  ON ALL TABLES IN SCHEMA public TO :"app_user";
-- Integrity tables: app may append/read audit and read migration ledger,
-- but must not rewrite history or delete audit rows (issue #11).
REVOKE INSERT, UPDATE, DELETE ON TABLE schema_migrations FROM :"app_user";
GRANT SELECT ON TABLE schema_migrations TO :"app_user";
REVOKE UPDATE, DELETE ON TABLE audit_logs FROM :"app_user";
GRANT SELECT, INSERT ON TABLE audit_logs TO :"app_user";
REVOKE ALL PRIVILEGES
  ON ALL SEQUENCES IN SCHEMA public FROM :"app_user";
GRANT USAGE, SELECT
  ON ALL SEQUENCES IN SCHEMA public TO :"app_user";
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_user";
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";
COMMIT;
SQL
} > "$role_plan"

PGPASSWORD=${PGPASSWORD:-} psql \
  --host="$BACKUP_DB_HOST" \
  --port="$BACKUP_DB_PORT" \
  --username="$BACKUP_DB_USER" \
  --dbname="$BACKUP_DB_NAME" \
  --no-password \
  --set=ON_ERROR_STOP=1 \
  --set=app_user="$APP_DB_USER" \
  --set=db_name="$BACKUP_DB_NAME" \
  --file="$role_plan"
