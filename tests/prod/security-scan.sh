#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
TRIVY_IMAGE=${TRIVY_IMAGE:-aquasec/trivy:0.72.0@sha256:cffe3f5161a47a6823fbd23d985795b3ed72a4c806da4c4df16266c02accdd6f}
BACKEND_IMAGE=${BACKEND_SCAN_IMAGE:-dcm-backend:security-scan}
NGINX_IMAGE=${NGINX_SCAN_IMAGE:-dcm-nginx:security-scan}
CACHE_DIR=${TRIVY_CACHE_DIR:-"$ROOT_DIR/tmp/trivy-cache"}

mkdir -p "$CACHE_DIR"

docker build \
  --file "$ROOT_DIR/backend/Dockerfile" \
  --tag "$BACKEND_IMAGE" \
  "$ROOT_DIR/backend"
docker build \
  --file "$ROOT_DIR/deploy/nginx/Dockerfile" \
  --tag "$NGINX_IMAGE" \
  "$ROOT_DIR"

for image in "$BACKEND_IMAGE" "$NGINX_IMAGE"; do
  echo "Full HIGH/CRITICAL report for $image (including unfixed upstream findings)"
  docker run --rm \
    --volume /var/run/docker.sock:/var/run/docker.sock \
    --volume "$CACHE_DIR:/root/.cache/trivy" \
    "$TRIVY_IMAGE" \
    image \
    --docker-host unix:///var/run/docker.sock \
    --scanners vuln \
    --severity HIGH,CRITICAL \
    --exit-code 0 \
    --skip-version-check \
    --no-progress \
    "$image"
  echo "Blocking fixable HIGH/CRITICAL findings for $image"
  docker run --rm \
    --volume /var/run/docker.sock:/var/run/docker.sock \
    --volume "$CACHE_DIR:/root/.cache/trivy" \
    "$TRIVY_IMAGE" \
    image \
    --docker-host unix:///var/run/docker.sock \
    --scanners vuln \
    --severity HIGH,CRITICAL \
    --ignore-unfixed \
    --exit-code 1 \
    --skip-version-check \
    --no-progress \
    "$image"
done

echo "Trivy fixable HIGH/CRITICAL image gate passed"
