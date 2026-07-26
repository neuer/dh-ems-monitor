#!/bin/sh
set -eu

MIGRATIONS_DIR=${MIGRATIONS_DIR:-/opt/dcm/migrations}
BACKUP_DB_HOST=${BACKUP_DB_HOST:-timescaledb}
BACKUP_DB_PORT=${BACKUP_DB_PORT:-5432}
BACKUP_DB_NAME=${BACKUP_DB_NAME:-dcm}
BACKUP_DB_USER=${BACKUP_DB_USER:-dcm}

case "$MIGRATIONS_DIR" in
  /*) ;;
  *)
    echo "MIGRATIONS_DIR must be absolute" >&2
    exit 2
    ;;
esac

psql_base() {
  psql \
    --host="$BACKUP_DB_HOST" \
    --port="$BACKUP_DB_PORT" \
    --username="$BACKUP_DB_USER" \
    --dbname="$BACKUP_DB_NAME" \
    --no-password \
    --set=ON_ERROR_STOP=1 \
    "$@"
}

psql_base <<'SQL'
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
SQL

found=0
for file in "$MIGRATIONS_DIR"/[0-9][0-9][0-9]_*.sql; do
  [ -f "$file" ] || continue
  found=1
  name=${file##*/}
  version=${name%.sql}
  version_prefix=${version%%_*}
  version_suffix=${version#*_}
  case "$version_prefix:$version_suffix" in
    [0-9][0-9][0-9]:*[!a-z0-9_]* | [0-9][0-9][0-9]:)
      echo "invalid migration filename: $name" >&2
      exit 2
      ;;
    [0-9][0-9][0-9]:*) ;;
    *)
      echo "invalid migration filename: $name" >&2
      exit 2
      ;;
  esac
  checksum=$(sha256sum "$file" | awk '{print $1}')
  case "$checksum" in
    [0-9a-f][0-9a-f][0-9a-f][0-9a-f]* ) ;;
    *)
      echo "failed to hash migration: $name" >&2
      exit 2
      ;;
  esac
  applied=$(psql_base --tuples-only --no-align \
    --command="SELECT checksum FROM schema_migrations WHERE version = '$version';")
  if [ -n "$applied" ]; then
    if [ "$applied" != "$checksum" ]; then
      echo "migration checksum mismatch: $version" >&2
      exit 1
    fi
    continue
  fi

  migration_body=$file
  sanitized_body=
  has_begin=0
  has_commit=0
  if grep -Eq '^[[:space:]]*BEGIN;[[:space:]]*$' "$file"; then
    has_begin=1
  fi
  if grep -Eq '^[[:space:]]*COMMIT;[[:space:]]*$' "$file"; then
    has_commit=1
  fi
  if [ "$has_begin" -ne "$has_commit" ]; then
    echo "unbalanced migration transaction wrapper: $name" >&2
    exit 2
  fi
  if [ "$has_begin" -eq 1 ]; then
    sanitized_body=$(mktemp)
    sed \
      -e '/^[[:space:]]*BEGIN;[[:space:]]*$/d' \
      -e '/^[[:space:]]*COMMIT;[[:space:]]*$/d' \
      "$file" > "$sanitized_body"
    migration_body=$sanitized_body
  fi

  plan=$(mktemp)
  cleanup_plan() {
    rm -f "$plan"
    if [ -n "$sanitized_body" ]; then
      rm -f "$sanitized_body"
    fi
  }
  trap cleanup_plan EXIT INT TERM
  {
    printf '\\set ON_ERROR_STOP on\n'
    printf 'BEGIN;\n'
    printf "SELECT pg_advisory_xact_lock(1146309957);\n"
    printf "SELECT NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = '%s') AS apply_migration \\gset\n" "$version"
    printf '\\if :apply_migration\n'
    printf "\\i '%s'\n" "$migration_body"
    printf "INSERT INTO schema_migrations(version, checksum) VALUES ('%s', '%s');\n" "$version" "$checksum"
    printf '\\else\n'
    printf "SELECT checksum = '%s' AS checksum_matches FROM schema_migrations WHERE version = '%s' \\gset\n" "$checksum" "$version"
    printf '\\if :checksum_matches\n'
    printf '\\else\n'
    printf "\\echo 'migration checksum mismatch: %s'\n" "$version"
    printf '\\quit 1\n'
    printf '\\endif\n'
    printf '\\endif\n'
    printf 'COMMIT;\n'
  } > "$plan"
  psql_base --file="$plan"
  cleanup_plan
  trap - EXIT INT TERM
done

if [ "$found" -ne 1 ]; then
  echo "no migrations found" >&2
  exit 2
fi

psql_base --tuples-only --no-align \
  --command="SELECT version || ' ' || checksum FROM schema_migrations ORDER BY version;"
