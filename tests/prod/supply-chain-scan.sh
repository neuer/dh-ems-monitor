#!/bin/sh
# Issue #70: release gates beyond image CVEs -- secrets, dependencies, IaC
# and an SBOM. Every tool is pinned by digest so a gate cannot silently
# change what it accepts.
set -eu

ROOT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
REPORT_DIR=${SUPPLY_CHAIN_REPORT_DIR:-"$ROOT_DIR/tmp/supply-chain"}

TRIVY_IMAGE=${TRIVY_IMAGE:-aquasec/trivy:0.72.0@sha256:cffe3f5161a47a6823fbd23d985795b3ed72a4c806da4c4df16266c02accdd6f}
GITLEAKS_IMAGE=${GITLEAKS_IMAGE:-zricethezav/gitleaks:v8.24.0@sha256:2bcceac45179b3a91bff11a824d0fb952585b429e54fc928728b1d4d5c3e5176}
CACHE_DIR=${TRIVY_CACHE_DIR:-"$ROOT_DIR/tmp/trivy-cache"}
mkdir -p "$CACHE_DIR" "$REPORT_DIR"

fail() {
  echo "supply-chain gate failed: $1" >&2
  exit 1
}

# --- exception policy -------------------------------------------------------
# Checked first: an expired exception must fail the build before any scanner
# has a chance to be silenced by it.
echo "== security exception policy =="
"${PYTHON:-python3}" "$ROOT_DIR/scripts/check_security_exceptions.py" \
  || fail "security exceptions are invalid or expired"

# --- secrets ----------------------------------------------------------------
# Full history, not just the working tree: a credential removed in a later
# commit is still published once the repository is.
echo "== secret scanning (full history) =="
docker run --rm \
  --volume "$ROOT_DIR:/repo:ro" \
  --volume "$REPORT_DIR:/out" \
  "$GITLEAKS_IMAGE" \
  detect \
  --source /repo \
  --config /repo/.gitleaks.toml \
  --report-format sarif \
  --report-path /out/gitleaks.sarif \
  --redact \
  --exit-code 1 \
  || fail "secret scanning found candidate credentials"

# --- Python dependencies ----------------------------------------------------
# Scanned with Trivy rather than a second tool: it is already pinned by digest
# here, and it needs no Python tooling inside the venv. Trivy recognises pip
# lockfiles by the requirements.txt name, so the lock is staged under that name.
echo "== python dependency audit =="
PY_DEPS_DIR="$REPORT_DIR/python-deps"
rm -rf "$PY_DEPS_DIR"
mkdir -p "$PY_DEPS_DIR"
cp "$ROOT_DIR/backend/requirements.lock" "$PY_DEPS_DIR/requirements.txt"
docker run --rm \
  --volume "$PY_DEPS_DIR:/deps:ro" \
  --volume "$CACHE_DIR:/root/.cache/trivy" \
  --volume "$REPORT_DIR:/out" \
  "$TRIVY_IMAGE" \
  fs /deps \
  --scanners vuln \
  --severity HIGH,CRITICAL \
  --exit-code 1 \
  --format sarif \
  --output /out/python-deps.sarif \
  || fail "python dependencies have HIGH or CRITICAL vulnerabilities"

# --- npm dependencies -------------------------------------------------------
# `npm ci --no-audit` is used for install speed and reproducibility, so the
# advisory check has to be its own explicit step or it never runs at all.
echo "== npm dependency audit =="
(
  cd "$ROOT_DIR/frontend"
  npm audit --omit=dev --audit-level=high --json \
    > "$REPORT_DIR/npm-audit.json" \
    || fail "npm dependencies have high or critical advisories"
)

# --- infrastructure as code -------------------------------------------------
echo "== IaC and Dockerfile misconfiguration =="
docker run --rm \
  --volume "$ROOT_DIR:/repo:ro" \
  --volume "$CACHE_DIR:/root/.cache/trivy" \
  --volume "$REPORT_DIR:/out" \
  "$TRIVY_IMAGE" \
  config /repo \
  --severity HIGH,CRITICAL \
  --exit-code 1 \
  --format sarif \
  --output /out/trivy-config.sarif \
  --ignorefile /repo/deploy/.trivyignore \
  || fail "IaC scan found HIGH or CRITICAL misconfiguration"

# --- SBOM -------------------------------------------------------------------
# Produced for every release so a supply-chain advisory can be answered from
# an artifact rather than from a rebuild.
echo "== SBOM (CycloneDX) =="
docker run --rm \
  --volume "$ROOT_DIR:/repo:ro" \
  --volume "$CACHE_DIR:/root/.cache/trivy" \
  --volume "$REPORT_DIR:/out" \
  "$TRIVY_IMAGE" \
  fs /repo \
  --scanners license,vuln \
  --format cyclonedx \
  --output /out/sbom.cdx.json \
  || fail "SBOM generation failed"

echo "supply-chain gate passed; reports in $REPORT_DIR"
