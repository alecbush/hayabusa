# Benchmarks

Three benchmarks compare Hayabusa with other Python web frameworks: small HTTP routes, routes that query PostgreSQL, and WebSockets. The numbers come from one run of each on one machine, a shared virtual machine whose speed changes from hour to hour (between two runs of the HTTP benchmark most rows moved by less than 15%, and a few by far more: Flask on granian went from 17,478 to 27,980 requests per second on plain text). The PostgreSQL table was measured later than the other two, on another virtual machine of the same kind, and that machine was slower: BlackSheep on asyncpg did 15,179 single-row reads per second there and 21,303 in the run before it. Compare rows within a table, not across tables and not with numbers from elsewhere. Treat them as a ranking for these workloads, not as a promise for yours, and rerun them on your own hardware.

## Summary

- **HTTP, with the [Rust core](rust-core.md):** Hayabusa is the fastest framework measured on all three routes: 220,639 requests per second on plain text, 166,460 on JSON and 56,545 on the template route. The next best are socketify (174,677 text, 118,244 JSON) and Falcon on granian (37,544 template).
- **HTTP, pure Python, no dependencies:** Hayabusa is still first on the template route (48,722). On plain text (119,540) and JSON (104,784) it is second to socketify, a binding to the C++ uWebSockets server. With `orjson` installed its JSON (118,133) equals socketify's.
- **Against Django** (which ran without any middleware): about 4 to 6 times faster on text and JSON and 11 times faster on templates in pure Python; about 7 to 9 times and 13 times with the Rust core.
- **`@threaded` handlers**, the kind that talk to a database, do 54,000 to 86,000 requests per second before the database's own time.
- **PostgreSQL:** Hayabusa running raw SQL on psycopg is first on all three query routes (19,427 single-row reads per second against 15,179 for the fastest other framework). Its ORM does 4 to 5 times the work of Django's ORM and is level with the stacks that use asyncpg or psycopg directly, with no ORM.
- **WebSockets:** Hayabusa echoes the most messages (262,385 per second against 216,818 for aiohttp). Broadcasting to rooms of 16 it delivers 1,408,635 messages per second with one worker, second to socketify (1,494,028), and 2,022,428 with two workers.
- **The Rust core matters for small HTTP responses only.** It adds 59 to 85% on the text and JSON routes, 16% on the template route, no consistent gain on the PostgreSQL routes and nothing on WebSockets.

## HTTP routes

### Results

Requests per second (median of three runs) and 99th-percentile latency in milliseconds for text / JSON / HTML. Sorted by the HTML column.

| Framework | Server | text | json | html (template) | p99 ms |
|---|---|---:|---:|---:|---|
| **hayabusa + Rust core** | built in | 220,639 | 166,460 | 56,545 | 0.7 / 0.9 / 2.1 |
| **hayabusa + Rust core + orjson** | built in | 219,846 | 200,891 | 54,763 | 0.7 / 0.8 / 2.0 |
| **hayabusa, `@threaded` handlers** | built in | 85,380 | 85,923 | 53,624 | 2.5 / 1.5 / 2.3 |
| **hayabusa** | built in | 119,540 | 104,784 | 48,722 | 2.0 / 1.6 / 2.7 |
| **hayabusa + orjson** | built in | 122,563 | 118,133 | 46,901 | 2.5 / 1.1 / 2.8 |
| falcon | granian | 90,396 | 81,680 | 37,544 | 6.0 / 7.7 / 12.1 |
| bottle | granian | 85,453 | 92,998 | 36,345 | 1.7 / 1.4 / 4.8 |
| socketify | built in (C++) | 174,677 | 118,244 | 36,274 | 0.8 / 1.0 / 3.1 |
| blacksheep | granian | 59,064 | 51,870 | 34,006 | 2.4 / 2.2 / 4.6 |
| blacksheep | uvicorn | 97,267 | 78,050 | 33,709 | 1.7 / 2.1 / 3.8 |
| aiohttp | gunicorn uvloop worker | 85,501 | 76,124 | 33,474 | 1.5 / 1.8 / 3.9 |
| sanic | built in | 79,201 | 70,647 | 32,369 | 1.7 / 1.9 / 3.9 |
| starlette | uvicorn | 87,022 | 71,317 | 32,352 | 1.5 / 2.3 / 4.0 |
| starlette | granian | 54,401 | 51,960 | 30,882 | 2.6 / 2.8 / 4.9 |
| litestar | uvicorn | 47,236 | 47,210 | 25,907 | 3.1 / 3.0 / 5.4 |
| robyn | built in (Rust) | 46,693 | 45,008 | 24,298 | 2.0 / 2.0 / 4.1 |
| litestar | granian | 42,955 | 43,566 | 21,324 | 3.3 / 3.1 / 7.0 |
| fastapi | uvicorn | 24,398 | 22,930 | 16,507 | 5.3 / 5.6 / 8.0 |
| fastapi | granian | 20,426 | 19,966 | 14,125 | 7.6 / 7.2 / 8.5 |
| falcon | gunicorn gthread | 20,102 | 18,519 | 13,560 | 21.6 / 25.5 / 38.6 |
| bottle | gunicorn gthread | 18,240 | 16,107 | 12,831 | 26.4 / 35.3 / 43.2 |
| tornado | built in | 15,659 | 14,823 | 12,109 | 6.0 / 10.8 / 12.6 |
| flask | granian | 27,980 | 15,808 | 11,742 | 11.8 / 21.5 / 26.7 |
| flask | gunicorn gthread | 12,045 | 11,335 | 9,102 | 39.1 / 37.6 / 47.0 |
| django | granian | 29,714 | 17,937 | 4,444 | 5.0 / 20.0 / 78.1 |
| django | gunicorn gthread | 11,136 | 11,435 | 1,251 | 38.5 / 44.4 / 62.5 |

For scale, Node.js 22 with its built-in `http` module and two `cluster` workers did about 132,000 / 125,000 / 74,000 in an earlier run of this harness on the same machine (`bench/xlang/node-cluster.js`).

The `@threaded` row beats the inline pure-Python row on the template route. Rendering then runs on a pool thread while the event loop reads and writes sockets, and those system calls do not hold the interpreter lock.

### How close to the limit

`bench/python/limit.py` measures the most requests per second this harness can count, and how close Hayabusa with the Rust core comes to it. It serves the exact bytes Hayabusa sends from `bench/python/ceiling.c`, a C server that does no HTTP or framework work at all, under the same pinning and `wrk` settings. One run, on a later virtual machine of the same kind as the table above:

| Route | hayabusa + Rust core | ceiling | hayabusa / ceiling | CPU busy at the ceiling, server / `wrk` | Python per request | C server busy for as long as that Python | 5 × hayabusa |
|---|---:|---:|---:|---|---:|---:|---:|
| `/text` | 224,796 | 298,353 | 75% | 97% 98% / 97% 97% | 1.2 µs | 298,353 | 1,123,980 |
| `/json` | 197,943 | 296,768 | 66% | 94% 94% / 98% 98% | 1.6 µs | 281,789 | 989,715 |
| `/html` | 65,646 | 283,736 | 23% | 90% 92% / 99% 97% | 9.6 µs | 104,794 | 328,230 |

- **The ceiling is the load generator.** At about 290,000 requests per second the two CPUs that run `wrk` are fully busy, whatever the server does. No server can show more than that here, so on `/text` and `/json` Hayabusa can still gain at most 33% and 50%.
- **On `/html` the limit is Python.** Rendering the 20-row template takes 9.6 µs of Python per request. A C server that only waits that long per request does 104,794, so no server that runs this template in Python can do more on two cores. Below that, the gap is the event loop and the cold caches of a busy server.
- **Five times the throughput is out of reach on every route.** It is above the ceiling on all three.

The same session measured the Rust-core rows before and after the changes that made the request path shorter (fewer calls per request, a JSON encoder built once, templates compiled to functions): 163,377 → 223,543 on `/text`, 127,816 → 194,838 on `/json`, and 54,793 → 64,224 on `/html`. Without the core: 96,498 → 105,664, 78,817 → 94,501, and 45,498 → 49,059. The table above predates them.

### What was measured

Every app serves the same three routes (`bench/python/common.py`):

| Route | Response |
|---|---|
| `/text` | `Hello, World!` |
| `/json` | `{"message": "Hello, World!"}`, serialized on every request |
| `/html` | a 20-row HTML table rendered from a template on every request, with escaping on |

Hayabusa renders with its own template engine. Django renders with Django templates. Every other framework renders the same template with Jinja2, compiled once at start.

### Method

- Machine: a 4-core virtual machine (Intel Xeon, 2.1 GHz), Linux 6.18, Python 3.13.18.
- Every server runs 2 worker processes pinned to CPUs 0 and 1. The load generator, `wrk` 4.1 with 2 threads and 64 keep-alive connections, is pinned to CPUs 2 and 3.
- Each route gets a 1-second warm-up, then three 4-second runs. The table shows the median.
- Before a server is measured, each response body is checked. A server that answers wrongly counts as failed, not as fast. No run reported an error status or a socket error.
- Access logs are off everywhere, and log levels are set to errors only.
- The `hayabusa` rows without "Rust core" run with the core switched off, and those without "orjson" on an interpreter that does not have it. The plain `hayabusa` row is therefore what the zero-dependency install does.

Versions: Django 6.1.4, Flask 3.1.3, Falcon 4.4.0, Bottle 0.13.5, FastAPI 0.165.1, Starlette 1.10.0, Litestar 2.25.0, BlackSheep 2.6.4, Sanic 25.12.1, aiohttp 3.14.5, Tornado 6.6.2, Robyn 0.88.0, socketify 0.0.31, gunicorn 27.0.1, uvicorn 0.55.0 (with uvloop 0.22.1 and httptools 0.9.0), granian 2.8.10, Jinja2 3.1.6, orjson 3.13.0. The Rust core was built with Rust 1.97 and PyO3 0.30.

Servers: WSGI frameworks run on gunicorn (threaded workers, 8 threads each) and on granian. ASGI frameworks run on uvicorn (uvloop and httptools) and on granian. Frameworks that ship a server use it.

## PostgreSQL

Requests per second (median of three runs) and 99th-percentile latency in milliseconds for three routes that each run one query against PostgreSQL 16. Sorted by `/db/one`.

| Stack | Server | /db/one | /db/many | /db/update | p99 ms |
|---|---|---:|---:|---:|---|
| **hayabusa, raw SQL** | built in | 19,427 | 13,844 | 18,483 | 10.0 / 10.7 / 11.3 |
| **hayabusa ORM + Rust core** | built in | 17,134 | 10,881 | 17,116 | 9.6 / 12.2 / 12.6 |
| blacksheep + asyncpg | uvicorn | 15,179 | 11,068 | 13,838 | 8.3 / 10.8 / 12.0 |
| **hayabusa ORM** | built in | 14,810 | 10,435 | 13,455 | 11.6 / 15.6 / 12.2 |
| sanic + asyncpg | built in | 14,107 | 11,801 | 13,992 | 9.4 / 10.4 / 11.3 |
| aiohttp + asyncpg | gunicorn uvloop worker | 14,018 | 10,807 | 15,009 | 9.9 / 12.6 / 11.2 |
| falcon + psycopg | granian | 13,761 | 10,997 | 15,474 | 21.0 / 20.8 / 18.2 |
| **hayabusa ORM, default 64 threads** | built in | 13,687 | 8,837 | 8,899 | 14.0 / 20.2 / 20.6 |
| starlette + asyncpg | uvicorn | 12,596 | 10,471 | 12,513 | 11.1 / 10.8 / 10.9 |
| fastapi + asyncpg | uvicorn | 7,825 | 4,717 | 7,764 | 16.1 / 25.3 / 19.0 |
| falcon + psycopg | gunicorn gthread | 3,381 | 3,191 | 2,950 | 73.0 / 71.9 / 65.7 |
| django ORM | granian | 3,165 | 2,102 | 3,333 | 67.3 / 75.3 / 58.0 |
| flask + SQLAlchemy ORM | granian | 2,137 | 1,668 | 1,714 | 86.5 / 87.0 / 95.9 |
| fastapi + SQLAlchemy async ORM | uvicorn | 1,924 | 1,624 | 1,654 | 81.0 / 75.7 / 93.8 |
| django ORM | gunicorn gthread | 1,551 | 1,201 | 1,279 | 140.9 / 163.3 / 141.2 |
| flask + SQLAlchemy ORM | gunicorn gthread | 818 | 1,149 | 451 | 197.8 / 135.7 / 227.5 |

Hayabusa's handlers are `@threaded` here, as every handler that queries a database should be.

- **Hayabusa's ORM** is level with the fastest stacks that use a driver directly, with no ORM, on all three routes: 14,810 single-row reads against 12,596 to 15,179 for the five of them. Repeated queries of one shape reuse their SQL text, so the ORM adds little to a read. In three further rounds that alternated the two, the ORM's medians were 16,229 single-row and 12,091 20-row reads against 14,274 and 11,797 for BlackSheep on asyncpg.
- **Against the other ORMs** it is 4 to 5 times faster than Django's ORM on granian, and 6 to 8 times faster than SQLAlchemy's ORM under Flask on granian or under FastAPI.
- **Hayabusa running raw SQL without the ORM** is first on all three routes. It uses psycopg, as the Falcon rows do.
- **The Rust core** row is 16% ahead of the plain ORM row on single-row reads here and was 2% ahead in the run before. That is the noise of this machine, not the core: the same code moved by as much between runs. The core only removes HTTP parsing, which is a small part of a request that runs a query.

### What was measured

A table of 10,000 rows (`id`, `name`, `price`). Each request runs one query (`bench/python/db_*.py`):

| Route | Query | Response |
|---|---|---|
| `/db/one` | one row by primary key, a random id per request | the row as JSON |
| `/db/many` | 20 rows starting at a random id, ordered by id | 20 rows as JSON |
| `/db/update` | set the price of one random row, committed | `{"updated": 1}` |

The stacks:

| Row | Database code |
|---|---|
| hayabusa ORM | Hayabusa's ORM on psycopg 3, one connection per pool thread |
| hayabusa, raw SQL | `db.sql()` on psycopg 3, without models |
| django ORM | Django's ORM on psycopg 3, connections kept open |
| flask + SQLAlchemy ORM | SQLAlchemy's ORM on psycopg 3 |
| fastapi + SQLAlchemy async ORM | SQLAlchemy's async ORM on asyncpg |
| falcon + psycopg | psycopg 3 with `psycopg_pool`, no ORM |
| the `+ asyncpg` rows | an asyncpg pool, no ORM |

### Method

The harness is the one used for the HTTP routes: 2 workers on CPUs 0 and 1, `wrk` with 64 connections, one warm-up and three 4-second runs per route, every response checked before the measurement. In addition:

- PostgreSQL 16.15 runs on the same machine, pinned to CPUs 2 and 3, which it shares with `wrk`. Connections use TCP on the loopback interface without TLS. `fsync` is off, so the update route measures the stacks and not the disk.
- In Hayabusa's runs the web workers were the limit, not the database: CPUs 0 and 1 were fully used while the two that PostgreSQL shares with `wrk` were about half idle.
- The table is vacuumed before each stack, so the updates of one stack do not slow the next one down.
- **Connections.** Every other stack may open 32 database connections per worker, and gunicorn and granian run 32 threads per worker. Hayabusa runs 8 pool threads per worker, each with one connection. Both settings were chosen from short trial runs. In the run before this one the others did the same or better with 32 than with 8 (Starlette on asyncpg: 20,000 against 16,700 requests per second on `/db/one`); that trial was not repeated. Hayabusa does better with 8 than with 32 (raw SQL: 20,925 against 17,740 on `/db/one`, and 21,164 against 12,835 on `/db/update`). The row "default 64 threads" shows Hayabusa without that tuning. [Concurrency](concurrency.md#how-many-threads) explains the effect.

Versions: asyncpg 0.32.0, psycopg 3.3.9 (binary) with psycopg-pool 3.3.3, SQLAlchemy 2.1.10.

## WebSockets

Messages per second (median of three runs) and 99th-percentile latency in milliseconds. Sorted by the echo column.

| Framework | Server | echo, 2 workers | p99 ms | room of 16, 1 worker | p99 ms |
|---|---|---:|---:|---:|---:|
| **hayabusa** | built in | 262,385 | 0.5 | 1,408,635 | 1.3 |
| aiohttp | gunicorn uvloop worker | 216,818 | 0.8 | 844,934 | 2.3 |
| socketify | built in (C++) | 148,965 | 0.8 | 1,494,028 | 1.3 |
| blacksheep | uvicorn | 140,880 | 1.0 | 380,218 | 5.1 |
| fastapi | uvicorn | 132,337 | 1.3 | 348,880 | 5.1 |
| starlette | uvicorn | 107,041 | 1.6 | 374,420 | 4.8 |
| litestar | uvicorn | 88,078 | 1.2 | 363,750 | 5.5 |
| sanic | built in | 65,520 | 2.1 | 202,944 | 8.2 |
| tornado | built in | 47,311 | 37.0 | 29,044 (293 late) | 2.3 |
| django channels | uvicorn | 14,432 | 6.5 | 9,318 | 133.2 |

Hayabusa with the room spread over **2 workers** delivered 2,022,428 messages per second (p99 1.0 ms). The other frameworks keep rooms in the memory of one process, so two workers would need a broker such as Redis between them; Hayabusa relays between its own workers.

- **Echo:** Hayabusa is first, ahead of aiohttp and socketify.
- **Room:** with one worker Hayabusa is second to socketify, whose publish/subscribe runs in C++, and ahead of the rest by a factor of 1.6 or more.
- **Tornado** delivered every message, but unevenly: under this load it served a few connections again and again while others waited. "(293 late)" counts the messages that took longer than 2 seconds to come back, over the three runs.
- **Django Channels** used its in-memory channel layer. With the Redis layer that a multi-process deployment needs, it would be slower.

### What was measured

A load generator written for this benchmark (`bench/wsload`, Rust) opens 64 connections and sends 32-byte text messages (`bench/python/ws_*.py` are the servers):

| Test | Workers | What happens | The number |
|---|---|---|---|
| echo | 2 | each connection sends a message, waits for it to come back, and sends the next | messages echoed per second |
| room | 1 | the connections sit in 4 rooms of 16; a message must reach all 16 members, the sender included; each connection sends its next message when its own has come back | messages delivered per second |

Latency is the time from sending a message to receiving one's own copy.

### Method

- Servers are pinned to CPUs 0 and 1, the load generator (2 threads) to CPUs 2 and 3. Each test has a 1-second warm-up and three 4-second runs.
- A run fails if an echo differs from what was sent, or if a room message reaches fewer than all 16 members. No framework failed.
- uvicorn serves WebSockets with the `websockets` library (17.4). Django Channels is 4.3.2. No framework had per-message compression in use: the load generator does not offer it.
- The Rust core plays no part: it handles plain HTTP requests only.
- Echo numbers vary more between runs than the HTTP numbers do. FastAPI and Starlette run the same WebSocket code and differ by more than 20% here. Treat differences below a quarter as noise.

## Caveats

- **The HTTP routes are small.** They measure the framework and its server: parsing, routing, building the response, writing it. A real handler spends most of its time in your code and your database, and the gap between frameworks shrinks accordingly. The PostgreSQL table shows by how much.
- **Inline handlers are the fast path.** The top Hayabusa rows of the HTTP table run handlers on the event loop, which is right for handlers that do not wait on anything. Handlers that query a database run `@threaded`; use that row, or the PostgreSQL table, for them.
- **Django ran with no middleware.** A default Django project runs seven middleware classes, so a real project is slower than the Django rows here. Hayabusa ran with no middleware either.
- **The load generator and the database share the machine.** They run on separate cores from the servers, but they share memory bandwidth and the kernel's loopback path with them. Absolute numbers on bare metal with a separate client machine will differ.
- **The database is a loopback hop away.** A query here takes well under a millisecond. Over a real network each query waits longer, which favours more threads and connections than these runs used and shrinks the differences between stacks.
- **One query per request, and `fsync` off.** Requests that run several queries, or wait for a disk, spend less of their time in the framework.
- **Two workers only.** Scaling with core count was not measured here.
- **One run of each benchmark.** Between two runs on this machine most HTTP rows moved by less than 15%, a few by far more, and WebSocket echo rows by 20% or more. Differences of that size mean nothing.
- **socketify and Robyn are not pure Python.** Their servers are C++ and Rust, and granian is Rust. Hayabusa's server is Python on top of the standard library, which is why it installs anywhere Python does; its Rust core is optional and takes over only the read, parse and write of simple requests.

## Reproduce

```bash
python -m venv bench-env
bench-env/bin/pip install -r bench/python/requirements.txt orjson
bench-env/bin/pip install -e . ./core          # ./core is the Rust core; it needs a Rust toolchain
export PY=bench-env/bin/python
python bench/python/run.py                     # HTTP routes; add names to run only those: run.py hayabusa django
python bench/python/run_db.py                  # PostgreSQL
python bench/python/run_ws.py                  # WebSockets
```

`wrk` and `taskset` must be installed, so the harness needs Linux. `run_db.py` needs `psql` and a PostgreSQL on 127.0.0.1:5433 that user `postgres` can reach without a password (`tests/pg_setup.sh` starts one) with `max_connections` above 128; pin it to CPUs 2 and 3. `run_ws.py` needs `cargo` to build the load generator.

Results print as tables and are saved to `bench/python/results.json`, `results_db.json` and `results_ws.json`.
