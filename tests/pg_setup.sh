#!/bin/bash
# Start the throwaway PostgreSQL that the Postgres test cases expect: 127.0.0.1:5433, TLS on,
# superuser "postgres" without a password, a SCRAM user, and an "items" table.
#   bash tests/pg_setup.sh [data-dir]        stop it with: pg_ctl -D <data-dir> stop
# Needs the PostgreSQL server binaries (Debian/Ubuntu: apt install postgresql). Run it as a normal
# user; PostgreSQL refuses to run as root.
set -euo pipefail
BIN=$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1 || true)
[ -n "$BIN" ] && PATH="$BIN:$PATH"
D=${1:-$(mktemp -d)/pg}
initdb -D "$D" -A trust -U postgres >/dev/null
openssl req -new -x509 -days 30 -nodes -subj "/CN=localhost" -out "$D/server.crt" -keyout "$D/server.key" 2>/dev/null
chmod 600 "$D/server.key"
cat >> "$D/postgresql.conf" <<CONF
port = 5433
ssl = on
listen_addresses = '127.0.0.1'
unix_socket_directories = '$D'
password_encryption = 'scram-sha-256'
fsync = off
CONF
cat > "$D/pg_hba.conf" <<HBA
local all all trust
host all bench_scram 127.0.0.1/32 scram-sha-256
host all all 127.0.0.1/32 trust
HBA
pg_ctl -D "$D" -l "$D/log" -w start >/dev/null
psql -h 127.0.0.1 -p 5433 -U postgres -q <<SQL
create role bench_scram login password 's3cret-scram';
create table items (id serial primary key, name text, price int);
insert into items (name, price) select 'item' || i, i from generate_series(1, 1000) i;
grant all on items to bench_scram;
grant all on sequence items_id_seq to bench_scram;
SQL
echo "PostgreSQL for tests is running on 127.0.0.1:5433 (data: $D)"
