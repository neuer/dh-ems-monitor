#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
PROJECT_NAME=${PROD_VERIFY_PROJECT_NAME:-dcm-prod-verify}
mkdir -p "$ROOT_DIR/tmp"
VERIFY_DIR=$(mktemp -d "$ROOT_DIR/tmp/prod-verify.XXXXXX")
COMPOSE_FILE="$ROOT_DIR/deploy/docker-compose.prod.yml"
ENV_FILE="$VERIFY_DIR/prod.env"
HTTPS_PORT=${PROD_VERIFY_HTTPS_PORT:-48443}
COLLECTOR_PORT=${PROD_VERIFY_COLLECTOR_PORT:-48800}

compose() {
  docker compose \
    --env-file "$ENV_FILE" \
    -p "$PROJECT_NAME" \
    -f "$COMPOSE_FILE" \
    "$@"
}

cleanup() {
  status=$?
  trap - EXIT INT TERM
  if [ -f "$ENV_FILE" ]; then
    compose down --volumes --remove-orphans || true
  fi
  if [ -d "$VERIFY_DIR" ]; then
    find "$VERIFY_DIR" -depth -delete
  fi
  exit "$status"
}
trap cleanup EXIT INT TERM

mkdir -p "$VERIFY_DIR/tls" "$VERIFY_DIR/secrets"
chmod 700 "$VERIFY_DIR" "$VERIFY_DIR/tls" "$VERIFY_DIR/secrets"

openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
  -subj "/CN=DCM Prod Verify Root" \
  -keyout "$VERIFY_DIR/tls/ca.key" \
  -out "$VERIFY_DIR/tls/ca.crt" >/dev/null 2>&1
openssl req -newkey rsa:2048 -nodes \
  -subj "/CN=localhost" \
  -keyout "$VERIFY_DIR/tls/server.key" \
  -out "$VERIFY_DIR/tls/server.csr" >/dev/null 2>&1
openssl x509 -req -days 1 -sha256 \
  -in "$VERIFY_DIR/tls/server.csr" \
  -CA "$VERIFY_DIR/tls/ca.crt" \
  -CAkey "$VERIFY_DIR/tls/ca.key" \
  -CAcreateserial \
  -extfile "$ROOT_DIR/tests/prod/verify-cert.ext" \
  -out "$VERIFY_DIR/tls/server.crt" >/dev/null 2>&1
chmod 600 "$VERIFY_DIR/tls/server.key" "$VERIFY_DIR/tls/ca.key"

db_owner_password=$(openssl rand -hex 24)
db_app_password=$(openssl rand -hex 24)
redis_password=$(openssl rand -hex 24)
jwt_secret=$(openssl rand -hex 32)
fernet_key=$(
  "$ROOT_DIR/.venv/bin/python" -c \
    'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
)
ad_password=$(openssl rand -hex 24)

printf '%s\n' "$db_owner_password" > "$VERIFY_DIR/secrets/postgres_password"
printf '%s\n' "$db_app_password" > "$VERIFY_DIR/secrets/database_app_password"
printf '%s\n' "$redis_password" > "$VERIFY_DIR/secrets/redis_password"
printf 'postgresql+asyncpg://dcm_app:%s@timescaledb:5432/dcm\n' \
  "$db_app_password" > "$VERIFY_DIR/secrets/database_url"
printf 'redis://:%s@redis:6379/0\n' \
  "$redis_password" > "$VERIFY_DIR/secrets/redis_url"
printf '%s\n' "$fernet_key" > "$VERIFY_DIR/secrets/secret_key"
printf '%s\n' "$jwt_secret" > "$VERIFY_DIR/secrets/jwt_secret"
printf '%s\n' "$ad_password" > "$VERIFY_DIR/secrets/ad_bind_password"
chmod 600 "$VERIFY_DIR"/secrets/*

{
  printf 'COMPOSE_PROJECT_NAME=%s\n' "$PROJECT_NAME"
  printf 'IMAGE_TAG=verify\n'
  printf 'HTTPS_PORT=%s\n' "$HTTPS_PORT"
  printf 'COLLECTOR_RECV_PORT=%s\n' "$COLLECTOR_PORT"
  printf 'POSTGRES_DB=dcm\n'
  printf 'POSTGRES_USER=dcm\n'
  printf 'APP_DB_USER=dcm_app\n'
  printf 'POSTGRES_PASSWORD_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/postgres_password"
  printf 'DATABASE_APP_PASSWORD_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/database_app_password"
  printf 'REDIS_PASSWORD_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/redis_password"
  printf 'DATABASE_URL_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/database_url"
  printf 'REDIS_URL_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/redis_url"
  printf 'SECRET_KEY_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/secret_key"
  printf 'JWT_SECRET_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/jwt_secret"
  printf 'AD_URL=ldaps://dc01.xtc.com\n'
  printf 'AD_BASE_DN=DC=xtc,DC=com\n'
  printf 'AD_BIND_USER=CN=svc-dcm,OU=Service,DC=xtc,DC=com\n'
  printf 'AD_BIND_PASSWORD_SECRET_FILE=%s\n' "$VERIFY_DIR/secrets/ad_bind_password"
  printf 'TLS_CERT_PATH=%s\n' "$VERIFY_DIR/tls/server.crt"
  printf 'TLS_KEY_PATH=%s\n' "$VERIFY_DIR/tls/server.key"
  printf 'OUTBOUND_CA_BUNDLE_PATH=%s\n' "$VERIFY_DIR/tls/ca.crt"
  printf 'DCM_EDGE_SUBNET=172.31.251.0/24\n'
  printf 'DCM_NGINX_EDGE_IP=172.31.251.10\n'
  printf 'DCM_API_EDGE_IP=172.31.251.11\n'
  printf 'API_TRUSTED_PROXIES=172.31.251.10/32\n'
  printf 'BACKUP_INTERVAL_SECONDS=86400\n'
  printf 'BACKUP_RETENTION_DAYS=7\n'
  printf 'WAL_RETENTION_DAYS=14\n'
  printf 'BACKUP_LOCK_STALE_SECONDS=60\n'
} > "$ENV_FILE"
chmod 600 "$ENV_FILE"

compose config --quiet
compose up -d --build

attempts=180
until curl --fail --silent --show-error --max-time 3 \
  --cacert "$VERIFY_DIR/tls/ca.crt" \
  "https://localhost:$HTTPS_PORT/healthz" \
  | grep -q '"status":"ok"'; do
  attempts=$((attempts - 1))
  if [ "$attempts" -le 0 ]; then
    compose ps
    compose logs --tail=120
    exit 1
  fi
  sleep 1
done

headers=$(
  curl --silent --show-error --head \
    --cacert "$VERIFY_DIR/tls/ca.crt" \
    "https://localhost:$HTTPS_PORT/"
)
printf '%s\n' "$headers" | grep -F "font-src 'self'" >/dev/null

services=$(compose config --services)
printf '%s\n' "$services" | grep -qx nginx
if printf '%s\n' "$services" | grep -Eq 'mock-ems|frontend'; then
  echo "production compose contains Mock or Vite frontend" >&2
  exit 1
fi

nginx_id=$(compose ps -q nginx)
collector_id=$(compose ps -q collector)
test -n "$(docker port "$nginx_id" 8443/tcp)"
test -n "$(docker port "$collector_id" 8800/tcp)"
for service in timescaledb redis api; do
  container_id=$(compose ps -q "$service")
  published_port=$(docker port "$container_id" 2>/dev/null || true)
  if [ -n "$published_port" ]; then
    echo "internal service port was published: $service" >&2
    exit 1
  fi
done

runtime_acl=$(
  compose exec -T timescaledb \
    psql -U dcm -d dcm --tuples-only --no-align \
    -v ON_ERROR_STOP=1 \
    -c "SELECT
          NOT rolsuper
          AND NOT rolcreatedb
          AND NOT rolcreaterole
          AND NOT rolreplication
          AND has_database_privilege('dcm_app', 'dcm', 'CONNECT')
          AND NOT has_database_privilege('dcm_app', 'dcm', 'TEMP')
          AND has_schema_privilege('dcm_app', 'public', 'USAGE')
          AND NOT has_schema_privilege('dcm_app', 'public', 'CREATE')
          AND has_table_privilege('dcm_app', 'alarms', 'SELECT,INSERT,UPDATE,DELETE')
          AND NOT has_table_privilege('dcm_app', 'alarms', 'TRUNCATE')
          AND has_table_privilege('dcm_app', 'schema_migrations', 'SELECT')
          AND NOT has_table_privilege('dcm_app', 'schema_migrations', 'INSERT')
          AND NOT has_table_privilege('dcm_app', 'schema_migrations', 'UPDATE')
          AND NOT has_table_privilege('dcm_app', 'schema_migrations', 'DELETE')
          AND has_table_privilege('dcm_app', 'audit_logs', 'SELECT,INSERT')
          AND NOT has_table_privilege('dcm_app', 'audit_logs', 'UPDATE')
          AND NOT has_table_privilege('dcm_app', 'audit_logs', 'DELETE')
        FROM pg_roles
        WHERE rolname = 'dcm_app';"
)
if [ "$runtime_acl" != "t" ]; then
  echo "runtime database role is not least-privileged" >&2
  exit 1
fi

# Issue #25: collector/worker are single-instance contracts.
collector_count=$(compose ps -q collector | wc -l | tr -d ' ')
worker_count=$(compose ps -q worker | wc -l | tr -d ' ')
if [ "$collector_count" != "1" ] || [ "$worker_count" != "1" ]; then
  echo "collector/worker must run as exactly one replica each" >&2
  exit 1
fi

PLAYWRIGHT_BROWSERS_PATH="$ROOT_DIR/tmp/playwright" \
PROD_VERIFY_URL="https://localhost:$HTTPS_PORT/" \
  node "$ROOT_DIR/tests/prod/font-check.mjs"

compose exec -T timescaledb \
  psql -U dcm -d dcm -v ON_ERROR_STOP=1 \
  -c "SELECT pg_switch_wal();" >/dev/null
compose exec -T backup sh -ec \
  'while [ -d /backups/.basebackup.lock ]; do sleep 1; done'
compose exec -T backup sh -ec \
  'mkdir /backups/.basebackup.lock; printf "1\n" > /backups/.basebackup.lock/started_at; printf "stale\n" > /backups/.basebackup.lock/owner'
compose run --rm --no-deps \
  --entrypoint /opt/dcm/backup/basebackup.sh backup
# shellcheck disable=SC2016 # 在 backup 容器内展开，不在宿主展开。
compose exec -T backup sh -ec \
  'test "$(find /backups/base -mindepth 1 -maxdepth 1 -type d | wc -l)" -ge 1; test "$(find /backups/wal -type f | wc -l)" -ge 1'

if [ "${PROD_VERIFY_RESTORE_DRILL:-1}" = "1" ]; then
  backup_id=$(compose ps -q backup)
  docker cp "$backup_id:/backups" "$VERIFY_DIR/restore-source"
  restore_source="$VERIFY_DIR/restore-source"
  if [ -d "$restore_source/backups/base" ]; then
    restore_source="$restore_source/backups"
  fi
  BACKUP_PATH="$restore_source" \
  RESTORE_REPORT_DIR="$VERIFY_DIR/restore-reports" \
    "$ROOT_DIR/tests/prod/restore-drill.sh"
fi

echo "production compose, TLS, isolation, fonts, migration, backup and restore verified"
