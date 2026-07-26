#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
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

mkdir -p "$VERIFY_DIR/tls"
chmod 700 "$VERIFY_DIR" "$VERIFY_DIR/tls"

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

db_password=$(openssl rand -hex 24)
redis_password=$(openssl rand -hex 24)
jwt_secret=$(openssl rand -hex 32)
fernet_key=$(
  "$ROOT_DIR/.venv/bin/python" -c \
    'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
)

{
  printf 'COMPOSE_PROJECT_NAME=%s\n' "$PROJECT_NAME"
  printf 'IMAGE_TAG=verify\n'
  printf 'HTTPS_PORT=%s\n' "$HTTPS_PORT"
  printf 'COLLECTOR_RECV_PORT=%s\n' "$COLLECTOR_PORT"
  printf 'POSTGRES_DB=dcm\n'
  printf 'POSTGRES_USER=dcm\n'
  printf 'POSTGRES_PASSWORD=%s\n' "$db_password"
  printf 'REDIS_PASSWORD=%s\n' "$redis_password"
  printf 'DATABASE_URL=postgresql+asyncpg://dcm:%s@timescaledb:5432/dcm\n' "$db_password"
  printf 'REDIS_URL=redis://:%s@redis:6379/0\n' "$redis_password"
  printf 'SECRET_KEY=%s\n' "$fernet_key"
  printf 'JWT_SECRET=%s\n' "$jwt_secret"
  printf 'AD_URL=ldaps://dc01.xtc.com\n'
  printf 'AD_BASE_DN=DC=xtc,DC=com\n'
  printf 'AD_BIND_USER=CN=svc-dcm,OU=Service,DC=xtc,DC=com\n'
  printf 'AD_BIND_PASSWORD=%s\n' "$(openssl rand -hex 24)"
  printf 'TLS_CERT_PATH=%s\n' "$VERIFY_DIR/tls/server.crt"
  printf 'TLS_KEY_PATH=%s\n' "$VERIFY_DIR/tls/server.key"
  printf 'BACKUP_INTERVAL_SECONDS=86400\n'
  printf 'BACKUP_RETENTION_DAYS=7\n'
  printf 'WAL_RETENTION_DAYS=14\n'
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
test -n "$(docker port "$nginx_id" 443/tcp)"
test -n "$(docker port "$collector_id" 8800/tcp)"
for service in timescaledb redis api; do
  container_id=$(compose ps -q "$service")
  published_port=$(docker port "$container_id" 2>/dev/null || true)
  if [ -n "$published_port" ]; then
    echo "internal service port was published: $service" >&2
    exit 1
  fi
done

PLAYWRIGHT_BROWSERS_PATH="$ROOT_DIR/tmp/playwright" \
PROD_VERIFY_URL="https://localhost:$HTTPS_PORT/" \
  node "$ROOT_DIR/tests/prod/font-check.mjs"

compose exec -T timescaledb \
  psql -U dcm -d dcm -v ON_ERROR_STOP=1 \
  -c "SELECT pg_switch_wal();" >/dev/null
compose exec -T backup sh -ec \
  'while [ -d /backups/.basebackup.lock ]; do sleep 1; done'
compose run --rm --no-deps \
  --entrypoint /opt/dcm/backup/basebackup.sh backup
compose exec -T backup sh -ec \
  'test "$(find /backups/base -mindepth 1 -maxdepth 1 -type d | wc -l)" -ge 1; test "$(find /backups/wal -type f | wc -l)" -ge 1'

echo "production compose, TLS, isolation, fonts and backup verified"
