#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
PROJECT_NAME=${SOAK_PROJECT_NAME:-dcm-perf-soak}
REPORT=${SOAK_REPORT:-"${ROOT_DIR}/tmp/a13-soak.json"}

export COMPOSE_PROJECT_NAME="$PROJECT_NAME"
export DB_PORT=${SOAK_DB_PORT:-55432}
export REDIS_PORT=${SOAK_REDIS_PORT:-56379}
export MOCK_EMS_PORT=${SOAK_MOCK_PORT:-59000}
export API_PORT=${SOAK_API_PORT:-58000}
export COLLECTOR_RECV_PORT=${SOAK_COLLECTOR_PORT:-58800}
export FRONTEND_PORT=${SOAK_FRONTEND_PORT:-55173}
export MOCK_DEVICES=500
export MOCK_POINTS=10000
export MOCK_PUSH_INTERVAL_S=${SOAK_PUSH_INTERVAL_S:-10}
export SOAK_DURATION_HOURS=${SOAK_DURATION_HOURS:-24}

if [ "$SOAK_DURATION_HOURS" -lt 24 ]; then
  echo "A13-soak requires at least 24 hours" >&2
  exit 2
fi

compose() {
  docker compose \
    --env-file "${ROOT_DIR}/.env" \
    -p "$PROJECT_NAME" \
    -f "${ROOT_DIR}/deploy/docker-compose.dev.yml" \
    -f "${ROOT_DIR}/tests/e2e/docker-compose.e2e.yml" \
    "$@"
}

cleanup() {
  if [ "${SOAK_KEEP:-0}" != "1" ]; then
    compose down --volumes --remove-orphans
  fi
}
trap cleanup EXIT INT TERM

wait_http() {
  url=$1
  attempts=$2
  while [ "$attempts" -gt 0 ]; do
    if curl --fail --silent --show-error --max-time 3 "$url" >/dev/null; then
      return 0
    fi
    attempts=$((attempts - 1))
    sleep 1
  done
  return 1
}

compose up -d --build timescaledb redis mock-ems api collector worker
wait_http "http://127.0.0.1:${API_PORT}/healthz" 300
wait_http "http://127.0.0.1:${MOCK_EMS_PORT}/mock/state" 180

"${ROOT_DIR}/.venv/bin/python" \
  "${ROOT_DIR}/tests/perf/collect_metrics.py" \
  --api "http://127.0.0.1:${API_PORT}" \
  --mock "http://127.0.0.1:${MOCK_EMS_PORT}" \
  --collector "http://127.0.0.1:${COLLECTOR_RECV_PORT}" \
  --db "postgresql://dcm:dcm_dev@127.0.0.1:${DB_PORT}/dcm" \
  --redis "redis://127.0.0.1:${REDIS_PORT}/0" \
  --duration "$((SOAK_DURATION_HOURS * 60 * 60))" \
  --output "$REPORT"
