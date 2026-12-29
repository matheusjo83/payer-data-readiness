#!/bin/sh
# Starts PostgreSQL and, if the data directory is empty, makes the database first. It takes the variables of the official image
# that this project uses: POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB, and the .sql files of /docker-entrypoint-initdb.d.
# It never runs as root: the image's user owns the data directory.
set -eu
[ "$1" = postgres ] || exec "$@"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  : "${POSTGRES_PASSWORD:?is needed to make the database}"
  user="${POSTGRES_USER:-postgres}" name="${POSTGRES_DB:-${POSTGRES_USER:-postgres}}"
  umask 077
  # An initialization that stopped halfway leaves files, and initdb then refuses the directory: nothing is written over.
  printf '%s\n' "$POSTGRES_PASSWORD" > /dev/shm/password
  initdb -D "$PGDATA" --username="$user" --pwfile=/dev/shm/password --auth-host=trust --auth-local=trust
  : > /dev/shm/password
  printf '\nhost all all all scram-sha-256\n' >> "$PGDATA/pg_hba.conf"
  # Only in a place of its own until it is ready: the health check must not find it before.
  sockets=/dev/shm
  pg_ctl -D "$PGDATA" -w start -o "-c listen_addresses='' -c unix_socket_directories=$sockets"
  run() { psql -v ON_ERROR_STOP=1 --no-psqlrc --host="$sockets" --username="$user" "$@"; }
  [ "$name" = postgres ] || printf 'CREATE DATABASE :"name";\n' | run --dbname=postgres -v name="$name"
  for file in /docker-entrypoint-initdb.d/*; do
    case "$file" in
      *.sql) echo "running $file"; run --dbname="$name" --file="$file" ;;
      '/docker-entrypoint-initdb.d/*') ;;
      *) echo "$file: only .sql files are run" >&2; exit 1 ;;
    esac
  done
  pg_ctl -D "$PGDATA" -m fast -w stop
fi
exec "$@"
