#!/bin/sh
set -eu

BACKUP_ROOT=${BACKUP_ROOT:-/backups}
BACKUP_RETENTION_DAYS=${BACKUP_RETENTION_DAYS:-7}
WAL_RETENTION_DAYS=${WAL_RETENTION_DAYS:-14}
BACKUP_DB_HOST=${BACKUP_DB_HOST:-timescaledb}
BACKUP_DB_PORT=${BACKUP_DB_PORT:-5432}
BACKUP_DB_NAME=${BACKUP_DB_NAME:-dcm}
BACKUP_DB_USER=${BACKUP_DB_USER:-dcm}

case "$BACKUP_ROOT" in
  /backups | /backups/*) ;;
  *)
    echo "BACKUP_ROOT must be /backups or a child of /backups" >&2
    exit 2
    ;;
esac
for value in "$BACKUP_RETENTION_DAYS" "$WAL_RETENTION_DAYS"; do
  case "$value" in
    '' | *[!0-9]* | 0)
      echo "retention values must be positive integers" >&2
      exit 2
      ;;
  esac
done

umask 077
mkdir -p "$BACKUP_ROOT/base" "$BACKUP_ROOT/wal"

lock_dir="$BACKUP_ROOT/.basebackup.lock"
if ! mkdir "$lock_dir" 2>/dev/null; then
  echo "base backup already running" >&2
  exit 75
fi

stamp=$(date -u '+%Y%m%dT%H%M%SZ')
partial_dir="$BACKUP_ROOT/base/.partial-$stamp-$$"
final_dir="$BACKUP_ROOT/base/$stamp"

cleanup() {
  if [ -d "$partial_dir" ]; then
    find "$partial_dir" -depth -delete
  fi
  rmdir "$lock_dir" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

pg_basebackup \
  --host="$BACKUP_DB_HOST" \
  --port="$BACKUP_DB_PORT" \
  --username="$BACKUP_DB_USER" \
  --pgdata="$partial_dir" \
  --format=plain \
  --wal-method=stream \
  --checkpoint=fast \
  --manifest-checksums=SHA256 \
  --no-password

test -s "$partial_dir/backup_manifest"
pg_verifybackup "$partial_dir"
(
  cd "$partial_dir"
  sha256sum backup_manifest > backup_manifest.sha256
)
mv "$partial_dir" "$final_dir"

# 只清理由本脚本管理的时间戳目录；WAL 多保留一轮完整基线周期。
find "$BACKUP_ROOT/base" \
  -mindepth 1 -maxdepth 1 -type d \
  -name '20????????T??????Z' \
  -mtime "+$BACKUP_RETENTION_DAYS" \
  -exec sh -ec 'for path do find "$path" -depth -delete; done' sh {} +
find "$BACKUP_ROOT/wal" \
  -mindepth 1 -maxdepth 1 -type f \
  -mtime "+$WAL_RETENTION_DAYS" \
  -delete

echo "base backup verified: $final_dir"
