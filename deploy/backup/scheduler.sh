#!/bin/sh
set -eu

BACKUP_INTERVAL_SECONDS=${BACKUP_INTERVAL_SECONDS:-86400}
case "$BACKUP_INTERVAL_SECONDS" in
  '' | *[!0-9]* | 0)
    echo "BACKUP_INTERVAL_SECONDS must be a positive integer" >&2
    exit 2
    ;;
esac

while :; do
  /opt/dcm/backup/basebackup.sh
  sleep "$BACKUP_INTERVAL_SECONDS"
done
