#!/bin/sh
# Daily PostgreSQL backup with retention (runs in the docker-compose "backup" service).
#
#   PGHOST / PGPORT / PGUSER / PGPASSWORD / PGDATABASE   standard libpq variables
#   BACKUP_DIR              where dumps go             (default /backups)
#   BACKUP_RETENTION_DAYS   delete dumps older than N  (default 14; the newest is always kept)
#
# Restore:  pg_restore --clean --if-exists -d "$PGDATABASE" /backups/prospector-<stamp>.dump
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
DB="${PGDATABASE:-prospector}"

case "$RETENTION_DAYS" in
  ''|*[!0-9]*) echo "backup: BACKUP_RETENTION_DAYS must be a whole number" >&2; exit 2 ;;
esac

mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%d-%H%M%S)"
final="$BACKUP_DIR/prospector-$stamp.dump"
tmp="$BACKUP_DIR/.prospector-$stamp.dump.partial"
trap 'rm -f "$tmp"' EXIT

# custom format: compressed, restorable table by table
pg_dump --format=custom --no-owner --dbname="$DB" --file="$tmp"
# refuse to keep a dump that pg_restore cannot read
pg_restore --list "$tmp" > /dev/null
mv "$tmp" "$final"
echo "backup: wrote $final ($(wc -c < "$final" | tr -d ' ') bytes)"

# retention: old dumps go, but never the newest one
# names carry a UTC timestamp, so glob order is age order: the last one is the newest
newest=""
for f in "$BACKUP_DIR"/prospector-*.dump; do newest="$f"; done
find "$BACKUP_DIR" -maxdepth 1 -name 'prospector-*.dump' -type f -mtime +"$RETENTION_DAYS" |
while IFS= read -r old; do
  if [ "$old" != "$newest" ]; then
    rm -f "$old"
    echo "backup: deleted $old (older than $RETENTION_DAYS days)"
  fi
done
