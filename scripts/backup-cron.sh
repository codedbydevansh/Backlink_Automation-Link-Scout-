#!/bin/sh
# Entrypoint of the "backup" service: run scripts/backup.sh on a cron schedule.
#   BACKUP_SCHEDULE   cron expression, UTC (default "30 3 * * *" = 03:30 daily)
#   BACKUP_ON_START   "1" to take a backup right away as well
set -eu
SCHEDULE="${BACKUP_SCHEDULE:-30 3 * * *}"

# cron jobs start with an empty environment: hand them the PG*/BACKUP_* variables,
# safely quoted by the shell itself
export -p | grep -E '^export (PG|BACKUP_)' > /tmp/backup.env
chmod 600 /tmp/backup.env

echo "$SCHEDULE . /tmp/backup.env && sh /scripts/backup.sh > /proc/1/fd/1 2> /proc/1/fd/2" \
  > /etc/crontabs/root
echo "backup: schedule '$SCHEDULE' (UTC), keeping ${BACKUP_RETENTION_DAYS:-14} days"

if [ "${BACKUP_ON_START:-0}" = "1" ]; then
  sh /scripts/backup.sh
fi
exec crond -f -l 8
