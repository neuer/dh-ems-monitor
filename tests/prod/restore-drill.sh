#!/bin/sh
set -eu

ROOT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
BACKUP_PATH=${BACKUP_PATH:?BACKUP_PATH is required}
POSTGRES_USER=${POSTGRES_USER:-dcm}
POSTGRES_DB=${POSTGRES_DB:-dcm}
RESTORE_IMAGE=${RESTORE_IMAGE:-timescale/timescaledb:2.17.2-pg16@sha256:4e459e217f00cbb09920c34d245501e63427e6767a495de57ce76823ff280f12}
RESTORE_REPORT_DIR=${RESTORE_REPORT_DIR:-"$ROOT_DIR/artifacts/restore-drills"}
MIGRATION_MIN_COUNT=${MIGRATION_MIN_COUNT:-13}

case "$BACKUP_PATH" in
  /*) ;;
  *)
    echo "BACKUP_PATH must be absolute" >&2
    exit 2
    ;;
esac
test -d "$BACKUP_PATH/base"
test -d "$BACKUP_PATH/wal"
case "$MIGRATION_MIN_COUNT" in
  '' | *[!0-9]* | 0)
    echo "MIGRATION_MIN_COUNT must be a positive integer" >&2
    exit 2
    ;;
esac

latest=$(
  find "$BACKUP_PATH/base" \
    -mindepth 1 -maxdepth 1 -type d \
    -name '20??????T??????Z' \
    -print \
  | sort \
  | tail -n 1
)
if [ -z "$latest" ]; then
  echo "no base backup found" >&2
  exit 1
fi
backup_name=${latest##*/}
stamp=$(date -u '+%Y%m%dT%H%M%SZ')
container="dcm-restore-drill-$stamp-$$"
volume="$container-data"
started_epoch=$(date -u '+%s')

cleanup() {
  status=$?
  trap - EXIT INT TERM
  docker rm -f "$container" >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
  exit "$status"
}
trap cleanup EXIT INT TERM

docker volume create "$volume" >/dev/null
docker run --rm \
  --user 0:0 \
  --mount "type=bind,src=$BACKUP_PATH,dst=/backup,readonly" \
  --mount "type=volume,src=$volume,dst=/var/lib/postgresql/data" \
  "$RESTORE_IMAGE" \
  sh -ec "
    pg_verifybackup '/backup/base/$backup_name'
    cp -a '/backup/base/$backup_name/.' /var/lib/postgresql/data/
    chown -R 70:70 /var/lib/postgresql/data
    chmod 0700 /var/lib/postgresql/data
    touch /var/lib/postgresql/data/recovery.signal
  "

docker run -d \
  --name "$container" \
  --network none \
  --mount "type=bind,src=$BACKUP_PATH/wal,dst=/restore/wal,readonly" \
  --mount "type=volume,src=$volume,dst=/var/lib/postgresql/data" \
  "$RESTORE_IMAGE" \
  postgres \
  -c archive_mode=off \
  -c "restore_command=cp /restore/wal/%f %p" \
  -c recovery_target_action=promote >/dev/null

attempts=240
until docker exec "$container" \
  pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; do
  attempts=$((attempts - 1))
  if [ "$attempts" -le 0 ]; then
    docker logs "$container"
    exit 1
  fi
  sleep 1
done

table_count=$(
  docker exec "$container" \
    psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --tuples-only --no-align \
    --command="SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';"
)
migration_count=$(
  docker exec "$container" \
    psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --tuples-only --no-align \
    --command="SELECT count(*) FROM schema_migrations;"
)
latest_point=$(
  docker exec "$container" \
    psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --tuples-only --no-align \
    --command="SELECT COALESCE(max(time)::text, 'none') FROM point_values;"
)
active_alarms=$(
  docker exec "$container" \
    psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    --tuples-only --no-align \
    --command="SELECT count(*) FROM alarms WHERE occurred AND NOT recovered AND NOT manual_closed;"
)

ended_epoch=$(date -u '+%s')
elapsed=$((ended_epoch - started_epoch))
if [ "$elapsed" -gt 7200 ]; then
  echo "restore drill exceeded the 2h RTO" >&2
  exit 1
fi
if [ "$table_count" -lt 20 ]; then
  echo "restored schema is incomplete" >&2
  exit 1
fi
if [ "$migration_count" -lt "$MIGRATION_MIN_COUNT" ]; then
  echo "restored migration ledger is incomplete" >&2
  exit 1
fi

mkdir -p "$RESTORE_REPORT_DIR"
report="$RESTORE_REPORT_DIR/$stamp.txt"
{
  printf 'backup=%s\n' "$backup_name"
  printf 'started_epoch=%s\n' "$started_epoch"
  printf 'ended_epoch=%s\n' "$ended_epoch"
  printf 'elapsed_seconds=%s\n' "$elapsed"
  printf 'public_tables=%s\n' "$table_count"
  printf 'schema_migrations=%s\n' "$migration_count"
  printf 'latest_point_utc=%s\n' "$latest_point"
  printf 'active_alarms=%s\n' "$active_alarms"
  printf 'result=PASS\n'
} > "$report"
chmod 600 "$report"

echo "isolated restore drill passed in ${elapsed}s: $report"
