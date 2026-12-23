#!/bin/sh
# Runs before the application starts (docker-compose service "db-setup").
#
# The database's own administrator can run programs on the server, so the application must not
# be it. This creates the user "prospector_app", which owns the project's databases and can do
# nothing outside them, and takes the administrator's password away: from then on the
# administrator can only sign in inside the container
# (docker compose exec postgres psql -U prospector). Safe to run again at every start.
set -eu
export PGHOST=/var/run/postgresql PGUSER=prospector PGOPTIONS="-c client_min_messages=warning"
: "${APP_PASSWORD:?}"

psql -q -v ON_ERROR_STOP=1 -d postgres <<'SQL'
\getenv password APP_PASSWORD
SELECT 'CREATE ROLE prospector_app'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'prospector_app') \gexec
ALTER ROLE prospector_app WITH LOGIN NOSUPERUSER CREATEDB NOCREATEROLE NOREPLICATION
  NOBYPASSRLS PASSWORD :'password';
ALTER ROLE prospector PASSWORD NULL;
SQL

databases="$(psql -At -d postgres -c \
  "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'")"
for db in $databases; do
  psql -q -v ON_ERROR_STOP=1 -d "$db" <<'SQL'
ALTER DATABASE :"DBNAME" OWNER TO prospector_app;
ALTER SCHEMA public OWNER TO prospector_app;
-- tables and views; a table takes its own sequences along
SELECT format('ALTER TABLE %s OWNER TO prospector_app', c.oid::regclass)
FROM pg_class c
WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND c.relowner <> 'prospector_app'::regrole \gexec
SELECT format('ALTER SEQUENCE %s OWNER TO prospector_app', c.oid::regclass)
FROM pg_class c
WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'S'
  AND c.relowner <> 'prospector_app'::regrole
  AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a', 'i')) \gexec
SELECT format('ALTER TYPE %s OWNER TO prospector_app', t.oid::regtype)
FROM pg_type t
WHERE t.typnamespace = 'public'::regnamespace AND t.typtype IN ('e', 'd')
  AND t.typowner <> 'prospector_app'::regrole \gexec
SQL
  echo "db-setup: $db belongs to prospector_app"
done
