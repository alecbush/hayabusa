#!/bin/sh
# Hayabusa (Rust core) vs Flask + SQLAlchemy on a simulated cheapest VPS: Postgres and the app share
# one CPU (CPU 0) and about 1 GB of memory. wrk runs outside the box on CPUs 2-3.
#     sh bench/lowspec/run.sh            (from the project root; needs docker, wrk, cargo)
# Both stacks get 2 worker processes. Flask uses the tuning of bench/python/run_db.py (gunicorn gthread,
# 32 threads, 32 database connections per worker); Hayabusa its defaults for that harness (8 threads).
# Measured 2026-12-09 (median of three 10 s runs, 64 connections; memory of the app container after load):
#                              /db/one      /db/many     /db/update   p99 /db/one   memory
#   hayabusa ORM + Rust core   9,072 req/s  5,821 req/s  3,720 req/s  15 ms          61 MiB
#   flask + SQLAlchemy ORM       747 req/s    753 req/s    919 req/s  214 ms        136 MiB
# Flask with 2x4 threads or 3 sync workers measured the same (~850 req/s on /db/one).
set -eu
W=${WHEELS:-$(mktemp -d)}
pip wheel -q -w "$W" ./core
pip wheel -q --no-deps -w "$W" .
pip download -q -d "$W" --only-binary=:all: --python-version 3.13 --platform manylinux_2_28_x86_64 \
    --platform manylinux2014_x86_64 "psycopg[binary]>=3.2" flask sqlalchemy gunicorn
docker build -q -f bench/lowspec/Dockerfile --build-context wheels="$W" -t hayabusa-lowspec . >/dev/null

BOX="--network host --cpuset-cpus 0 --cpus 1"
docker rm -f lowspec-db lowspec-app >/dev/null 2>&1 || true
docker run -d --name lowspec-db $BOX -m 384m -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16 -c port=5433 >/dev/null
until docker exec lowspec-db pg_isready -q -h 127.0.0.1 -p 5433; do sleep 1; done
psql() { docker exec lowspec-db psql -q -h 127.0.0.1 -p 5433 -U postgres -v ON_ERROR_STOP=1 -c "$1"; }
psql "DROP TABLE IF EXISTS bench_items"
psql "CREATE TABLE bench_items (id serial PRIMARY KEY, name text NOT NULL, price int NOT NULL) WITH (fillfactor = 50, autovacuum_enabled = false)"
psql "INSERT INTO bench_items (name, price) SELECT 'item' || g, g % 1000 FROM generate_series(1, 10000) g"
psql "VACUUM ANALYZE bench_items"

bench() {  # name, command...
    name=$1; shift
    docker run -d --name lowspec-app $BOX -m 512m -e WORKERS=2 hayabusa-lowspec "$@" >/dev/null
    until curl -sf -o /dev/null http://127.0.0.1:8000/db/one; do sleep 0.5; done
    for path in /db/one /db/many /db/update; do
        psql "VACUUM bench_items"; psql "CHECKPOINT"
        taskset -c 2,3 wrk -t2 -c64 -d3s "http://127.0.0.1:8000$path" >/dev/null  # warm-up
        for i in 1 2 3; do
            taskset -c 2,3 wrk -t2 -c64 -d10s --latency "http://127.0.0.1:8000$path" |
                awk -v n="$name" -v p="$path" '/Requests\/sec/ {r=$2} / 99%/ {l=$2} /Non-2xx|Socket errors/ {e=e" "$0}
                    END {printf "%-26s %-11s %10s req/s  p99 %8s %s\n", n, p, r, l, e}'
        done
    done
    echo "$name: memory after load $(docker stats --no-stream --format '{{.MemUsage}}' lowspec-app)"
    docker rm -f lowspec-app >/dev/null
}

bench "hayabusa ORM + Rust core" python db_hayabusa.py
bench "flask + SQLAlchemy ORM" gunicorn -w 2 -k gthread --threads 32 -b 127.0.0.1:8000 db_flask:app
docker rm -f lowspec-db >/dev/null
