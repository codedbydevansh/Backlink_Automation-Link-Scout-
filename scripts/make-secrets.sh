#!/bin/sh
# Creates the passwords of the database and of Redis in .env, and the two addresses that
# programs on this computer use. Lines that are already there stay, nothing is shown, and it is
# safe to run again. On Windows use make-secrets.ps1, which does the same.
set -eu
umask 077
file="${1:-$(dirname "$0")/../.env}"
[ -e "$file" ] || : > "$file"

value() {  # the value of $1 in the file, without quotes
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$file" | tail -n 1 | tr -d "\"'\r"
}
set_line() {  # replace or add NAME=value; every other line stays as it is
  temp="$file.new"
  grep -v "^[[:space:]]*$1[[:space:]]*=" "$file" > "$temp" || true
  [ -z "$(tail -c 1 "$temp")" ] || echo >> "$temp"
  printf '%s=%s\n' "$1" "$2" >> "$temp"
  cat "$temp" > "$file"  # not mv: keeps the file's owner and rights
  rm -f "$temp"
}
port() { printf '%s' "$(value "$1")" | grep -E '^[0-9]+$' || printf '%s' "$2"; }

for name in POSTGRES_PASSWORD REDIS_PASSWORD; do
  if [ -z "$(value "$name")" ]; then
    set_line "$name" "$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
    echo "$name: created"
  else
    echo "$name: already there"
  fi
done

here='(localhost|127\.0\.0\.1)'
if value DATABASE_URL | grep -Eq "^$|//prospector(_app)?:[^@]*@${here}[:/]" || [ -z "$(value DATABASE_URL)" ]; then
  set_line DATABASE_URL "postgresql+psycopg://prospector_app:$(value POSTGRES_PASSWORD)@localhost:$(port POSTGRES_PORT 55432)/prospector"
  echo "DATABASE_URL: set"
else
  echo "DATABASE_URL: not the database of docker-compose.yml, not changed"
fi
if value REDIS_URL | grep -Eq "^redis://(:[^@]*@)?$here:$(port REDIS_PORT 16379)(/|\$)" || [ -z "$(value REDIS_URL)" ]; then
  set_line REDIS_URL "redis://:$(value REDIS_PASSWORD)@localhost:$(port REDIS_PORT 16379)/0"
  echo "REDIS_URL: set"
else
  echo "REDIS_URL: not the Redis of docker-compose.yml, not changed"
fi
