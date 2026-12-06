"""Benchmark Hayabusa against other Python stacks on PostgreSQL.

    python bench/python/run_db.py [name-filter ...]

Same harness as run.py (2 workers on CPUs 0-1, wrk with 64 connections on CPUs 2-3, median of three
4 s runs). Needs a PostgreSQL on 127.0.0.1:5433 that user "postgres" can reach without a password
(tests/pg_setup.sh starts one) and psql. Pin that server to CPUs 2-3 so it does not take CPU time
from the web workers. Every other stack may open POOL (32) database connections per worker, which
measured better for them than 8; Hayabusa runs 8 pool threads per worker (one connection each), which
measured better for it than 32. The "default 64 threads" row shows what an untuned Hayabusa does.
The server needs max_connections above 128.

    /db/one      one row by primary key (a random id per request), as JSON
    /db/many     one query returning 20 rows, as JSON
    /db/update   one UPDATE of a random row
"""
import json
import subprocess
import sys

import run
from run import GRANIAN, GUNICORN, HPY, PY, UVICORN

GTHREAD = GUNICORN + ["-k", "gthread", "--threads", "32"]
GRANIAN_WSGI = GRANIAN + ["--interface", "wsgi", "--blocking-threads", "32"]
SERVERS = [
    ("hayabusa ORM", "built in", [HPY, "db_hayabusa.py"], {"HAYABUSA_CORE": "0"}),
    ("hayabusa ORM + Rust core", "built in", [HPY, "db_hayabusa.py"], {}),
    ("hayabusa, bare driver", "built in", [HPY, "db_hayabusa.py"], {"RAW": "1", "HAYABUSA_CORE": "0"}),
    ("hayabusa ORM, default 64 threads", "built in", [HPY, "db_hayabusa.py"], {"THREADS": "64", "HAYABUSA_CORE": "0"}),
    ("django ORM", "gunicorn gthread", GTHREAD + ["db_django:app"], {}),
    ("django ORM", "granian", GRANIAN_WSGI + ["db_django:app"], {}),
    ("flask + SQLAlchemy ORM", "gunicorn gthread", GTHREAD + ["db_flask:app"], {}),
    ("flask + SQLAlchemy ORM", "granian", GRANIAN_WSGI + ["db_flask:app"], {}),
    ("fastapi + SQLAlchemy async ORM", "uvicorn", UVICORN + ["db_fastapi:app"], {}),
    ("fastapi + asyncpg", "uvicorn", UVICORN + ["db_fastapi:app"], {"RAW": "1"}),
    ("falcon + psycopg", "gunicorn gthread", GTHREAD + ["db_falcon:app"], {}),
    ("falcon + psycopg", "granian", GRANIAN_WSGI + ["db_falcon:app"], {}),
    ("starlette + asyncpg", "uvicorn", UVICORN + ["db_starlette:app"], {}),
    ("blacksheep + asyncpg", "uvicorn", UVICORN + ["db_blacksheep:app"], {}),
    ("sanic + asyncpg", "built in", [PY, "db_sanic.py"], {}),
    ("aiohttp + asyncpg", "gunicorn uvloop worker", GUNICORN + ["-k", "aiohttp.GunicornUVLoopWebWorker", "db_aiohttp:app"], {}),
]


def one(body):
    o = json.loads(body)
    return o["name"] == "item%d" % o["id"] and type(o["price"]) is int


def many(body):
    rows = json.loads(body)
    return len(rows) == 20 and all(r["name"] == "item%d" % r["id"] for r in rows)


CHECKS = {"/db/one": one, "/db/many": many, "/db/update": lambda body: json.loads(body) == {"updated": 1}}
SETUP = ["DROP TABLE IF EXISTS bench_items",
         # autovacuum off and room in each page: the updates of one stack must not slow the next one down
         "CREATE TABLE bench_items (id serial PRIMARY KEY, name text NOT NULL, price int NOT NULL)"
         " WITH (fillfactor = 50, autovacuum_enabled = false)",
         "INSERT INTO bench_items (name, price) SELECT 'item' || g, g % 1000 FROM generate_series(1, 10000) g",
         "VACUUM ANALYZE bench_items"]


def psql(*statements):
    done = subprocess.run(["psql", "-h", "127.0.0.1", "-p", "5433", "-U", "postgres", "-q", "-v", "ON_ERROR_STOP=1"]
                          + [a for sql in statements for a in ("-c", sql)], capture_output=True, text=True)
    if done.returncode:
        sys.exit("cannot prepare the database: " + done.stderr.strip())


if __name__ == "__main__":
    psql(*SETUP)
    run.main(SERVERS, CHECKS, "results_db.json", before=lambda: psql("VACUUM bench_items", "CHECKPOINT"))
