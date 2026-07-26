#!/bin/sh
set -eu

BACKUP_ROOT=${BACKUP_ROOT:-/backups}
BACKUP_RETENTION_DAYS=${BACKUP_RETENTION_DAYS:-7}
WAL_RETENTION_DAYS=${WAL_RETENTION_DAYS:-14}
BACKUP_LOCK_STALE_SECONDS=${BACKUP_LOCK_STALE_SECONDS:-21600}
BACKUP_DB_HOST=${BACKUP_DB_HOST:-timescaledb}
BACKUP_DB_PORT=${BACKUP_DB_PORT:-5432}
BACKUP_DB_NAME=${BACKUP_DB_NAME:-dcm}
BACKUP_DB_USER=${BACKUP_DB_USER:-dcm}
PGPASSWORD_FILE=${PGPASSWORD_FILE:-}

if [ -z "${PGPASSWORD:-}" ] && [ -n "$PGPASSWORD_FILE" ]; then
  case "$PGPASSWORD_FILE" in
    /run/secrets/*) ;;
    *)
      echo "PGPASSWORD_FILE must be under /run/secrets" >&2
      exit 2
      ;;
  esac
  if [ ! -f "$PGPASSWORD_FILE" ]; then
    echo "PGPASSWORD_FILE is unavailable" >&2
    exit 2
  fi
  PGPASSWORD=$(sed -n '1p' "$PGPASSWORD_FILE")
  if [ -z "$PGPASSWORD" ]; then
    echo "PGPASSWORD_FILE is empty" >&2
    exit 2
  fi
  export PGPASSWORD
fi

case "$BACKUP_ROOT" in
  /backups | /backups/*) ;;
  *)
    echo "BACKUP_ROOT must be /backups or a child of /backups" >&2
    exit 2
    ;;
esac
for value in \
  "$BACKUP_RETENTION_DAYS" \
  "$WAL_RETENTION_DAYS" \
  "$BACKUP_LOCK_STALE_SECONDS"; do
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
  started_at=
  if [ -f "$lock_dir/started_at" ]; then
    started_at=$(sed -n '1p' "$lock_dir/started_at")
  fi
  now=$(date -u '+%s')
  case "$started_at" in
    '' | *[!0-9]*)
      if find "$lock_dir" -maxdepth 0 \
        -mmin "+$((BACKUP_LOCK_STALE_SECONDS / 60))" \
        | grep -q .; then
        age=$BACKUP_LOCK_STALE_SECONDS
      else
        age=0
      fi
      ;;
    *)
      age=$((now - started_at))
      ;;
  esac
  if [ "$age" -lt 0 ] || [ "$age" -lt "$BACKUP_LOCK_STALE_SECONDS" ]; then
    echo "base backup already running" >&2
    exit 75
  fi
  stale_lock="$BACKUP_ROOT/.basebackup.lock.stale-$$"
  if ! mv "$lock_dir" "$stale_lock" 2>/dev/null; then
    echo "base backup lock changed while recovering" >&2
    exit 75
  fi
  find "$stale_lock" -depth -delete
  if ! mkdir "$lock_dir" 2>/dev/null; then
    echo "base backup lock was reacquired" >&2
    exit 75
  fi
fi
owner="$$-$(date -u '+%s')-$(hostname)"
date -u '+%s' > "$lock_dir/started_at"
printf '%s\n' "$$" > "$lock_dir/pid"
hostname > "$lock_dir/hostname"
printf '%s\n' "$owner" > "$lock_dir/owner"

stamp=$(date -u '+%Y%m%dT%H%M%SZ')
partial_dir="$BACKUP_ROOT/base/.partial-$stamp-$$"
final_dir="$BACKUP_ROOT/base/$stamp"

cleanup() {
  if [ -d "$partial_dir" ]; then
    find "$partial_dir" -depth -delete
  fi
  if [ -f "$lock_dir/owner" ] \
    && [ "$(sed -n '1p' "$lock_dir/owner")" = "$owner" ]; then
    find "$lock_dir" -depth -delete
  fi
}
trap cleanup EXIT INT TERM

# 清理由非正常退出留下、且已超过锁超时的未完成目录。
find "$BACKUP_ROOT/base" \
  -mindepth 1 -maxdepth 1 -type d \
  -name '.partial-*' \
  -mmin "+$((BACKUP_LOCK_STALE_SECONDS / 60))" \
  -exec sh -ec 'for path do find "$path" -depth -delete; done' sh {} +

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
mv "$partial_dir" "$final_dir"

# 只清理由本脚本管理的时间戳目录；WAL 多保留一轮完整基线周期。
find "$BACKUP_ROOT/base" \
  -mindepth 1 -maxdepth 1 -type d \
  -name '20??????T??????Z' \
  -mtime "+$BACKUP_RETENTION_DAYS" \
  -exec sh -ec 'for path do find "$path" -depth -delete; done' sh {} +
find "$BACKUP_ROOT/wal" \
  -mindepth 1 -maxdepth 1 -type f \
  -mtime "+$WAL_RETENTION_DAYS" \
  -delete

echo "base backup verified: $final_dir"
