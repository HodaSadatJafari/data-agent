#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_BIN="${PG_BIN:-/usr/lib/postgresql/18/bin}"
PG_DATA="$ROOT/.local/postgres"
PG_SOCKET="$ROOT/.local/run"
export PGHOST="$PG_SOCKET" PGPORT=55432
export PGCONNECT_TIMEOUT=5

case "${1:-status}" in
  start)
    mkdir -p "$PG_SOCKET"
    chmod 700 "$PG_SOCKET"
    if [[ ! -f "$PG_DATA/PG_VERSION" ]]; then
      "$PG_BIN/initdb" -D "$PG_DATA" -U postgres --auth-local=trust --auth-host=scram-sha-256 --encoding=UTF8 --locale=C.UTF-8
    fi
    if ! "$PG_BIN/pg_ctl" -D "$PG_DATA" status >/dev/null 2>&1; then
      "$PG_BIN/pg_ctl" -D "$PG_DATA" -l "$ROOT/.local/postgres.log" \
        -o "-k '$PG_SOCKET' -p $PGPORT -c listen_addresses=''" start
    fi
    ;;
  load)
    DUMP="${2:-$ROOT/data/demo-20250901-3m.sql}"
    [[ -f "$DUMP" ]] || { echo "Missing SQL dump: $DUMP" >&2; exit 1; }
    EXISTS="$("$PG_BIN/psql" -X -U postgres -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname = 'demo'")"
    [[ -z "$EXISTS" ]] || { echo "Database demo already exists; refusing to overwrite it." >&2; exit 1; }
    # The upstream dump starts with DROP DATABASE demo. Skip it on first import.
    sed '/^DROP DATABASE demo;$/d' "$DUMP" | \
      "$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -U postgres -d postgres \
      > "$ROOT/.local/import.log" 2>&1
    "$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -U postgres -d demo -f "$ROOT/sql/reader.sql"
    "$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -U postgres -d demo -c 'ANALYZE;'
    ;;
  psql)
    shift
    exec "$PG_BIN/psql" -X -v ON_ERROR_STOP=1 -U airline_reader -d demo "$@"
    ;;
  status)
    exec "$PG_BIN/pg_ctl" -D "$PG_DATA" status
    ;;
  stop)
    exec "$PG_BIN/pg_ctl" -D "$PG_DATA" -m fast stop
    ;;
  *)
    echo "Usage: bash scripts/db.sh {start|load [dump.sql]|psql [psql options]|status|stop}" >&2
    exit 2
    ;;
esac
