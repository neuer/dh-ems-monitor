#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
PROJECT_NAME=${E2E_PROJECT_NAME:-dcm-e2e}

export COMPOSE_PROJECT_NAME="$PROJECT_NAME"
export DB_PORT="${E2E_DB_PORT:-35432}"
export REDIS_PORT="${E2E_REDIS_PORT:-36379}"
export MOCK_EMS_PORT="${E2E_MOCK_PORT:-39000}"
export API_PORT="${E2E_API_PORT:-38000}"
export COLLECTOR_RECV_PORT="${E2E_COLLECTOR_PORT:-38800}"
export FRONTEND_PORT="${E2E_FRONTEND_PORT:-35173}"
export MOCK_DEVICES="${E2E_MOCK_DEVICES:-16}"
export MOCK_POINTS="${E2E_MOCK_POINTS:-100}"
export MOCK_PUSH_INTERVAL_S="${E2E_MOCK_PUSH_INTERVAL_S:-1}"
export E2E_API_URL="http://127.0.0.1:${API_PORT}"
export E2E_MOCK_URL="http://127.0.0.1:${MOCK_EMS_PORT}"
export E2E_FRONTEND_URL="http://127.0.0.1:${FRONTEND_PORT}"
export E2E_DB_DSN="postgresql://dcm:dcm_dev@127.0.0.1:${DB_PORT}/dcm"
export E2E_REDIS_URL="redis://127.0.0.1:${REDIS_PORT}/0"
export PLAYWRIGHT_BROWSERS_PATH="${ROOT_DIR}/tmp/playwright"

compose() {
  docker compose \
    --env-file "${ROOT_DIR}/.env" \
    -p "$PROJECT_NAME" \
    -f "${ROOT_DIR}/deploy/docker-compose.dev.yml" \
    -f "${ROOT_DIR}/tests/e2e/docker-compose.e2e.yml" \
    "$@"
}

cleanup() {
  if [ "${E2E_KEEP:-0}" != "1" ]; then
    compose down --volumes --remove-orphans
  fi
}
trap cleanup EXIT INT TERM

wait_http() {
  url=$1
  attempts=$2
  header=${3:-}
  while [ "$attempts" -gt 0 ]; do
    if [ -n "$header" ]; then
      ok=$(curl --fail --silent --show-error --max-time 3 -H "$header" "$url" >/dev/null && echo 1 || true)
    else
      ok=$(curl --fail --silent --show-error --max-time 3 "$url" >/dev/null && echo 1 || true)
    fi
    if [ "$ok" = "1" ]; then
      return 0
    fi
    attempts=$((attempts - 1))
    sleep 1
  done
  return 1
}

compose up -d --build
wait_http "${E2E_API_URL}/healthz" 180
# dev compose 默认给 /mock/* 启用 MOCK_CONTROL_TOKEN（issue #41），等待需带令牌
wait_http "${E2E_MOCK_URL}/mock/state" 90 "X-Mock-Token: ${MOCK_CONTROL_TOKEN:-dev-mock-control-token}"
wait_http "${E2E_FRONTEND_URL}/" 180

if [ "${E2E_SKIP_ACCEPTANCE:-0}" != "1" ]; then
  "${ROOT_DIR}/.venv/bin/python" -m pytest \
    "${ROOT_DIR}/tests/e2e/test_acceptance.py" \
    -m "not external" \
    -q \
    -W error

  compose restart api collector worker
  wait_http "${E2E_API_URL}/healthz" 180
  export E2E_A6_RESTARTED=1
  "${ROOT_DIR}/.venv/bin/python" -m pytest \
    "${ROOT_DIR}/tests/e2e/test_acceptance.py" \
    -m external \
    -q \
    -W error
fi

if [ "${E2E_SKIP_BROWSER_INSTALL:-0}" != "1" ]; then
  npm exec --prefix "${ROOT_DIR}/frontend" -- \
    playwright install chromium webkit
  if [ "${E2E_EDGE_CHANNEL:-0}" = "1" ]; then
    npm exec --prefix "${ROOT_DIR}/frontend" -- \
      playwright install msedge
  fi
fi
if [ "${E2E_UPDATE_SNAPSHOTS:-0}" = "1" ]; then
  npm run --prefix "${ROOT_DIR}/frontend" test:e2e -- --update-snapshots
else
  npm run --prefix "${ROOT_DIR}/frontend" test:e2e
fi
