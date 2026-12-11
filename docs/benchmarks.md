# Benchmarks

Three benchmarks compare Hayabusa with other Python web frameworks: small HTTP routes, routes that query PostgreSQL, and WebSockets. The numbers come from one run of each, all three on the same shared virtual machine within a few hours (the HTTP table last). Its speed changes from hour to hour, and machines of the same kind differ: between two runs of the HTTP benchmark on this machine most rows moved by less than 15% and a few by far more (Falcon on granian went from 60,612 to 91,467 requests per second on plain text, Bottle on granian from 75,219 to 58,772), so compare rows within one table, and small gaps between frameworks mean nothing. Compare rows within a table, not across tables and not with numbers from elsewhere. Treat them as a ranking for these workloads, not as a promise for yours, and rerun them on your own hardware.

## Summary

- **HTTP, with the [Rust core](rust-core.md):** Hayabusa is the fastest framework measured on all three routes: 225,228 requests per second on plain text, 193,274 on JSON and 77,657 on the template route. The next best are socketify (140,332 text, 102,513 JSON and 29,559 template).
- **HTTP, pure Python, no dependencies:** Hayabusa is first on the template route (51,105) and level with socketify, a binding to the C++ uWebSockets server, on JSON (103,297 against 102,513). On plain text (108,912) it is second to socketify (140,332). `orjson` does not change its numbers.
- **Against Django** (which ran without any middleware, on its faster server, granian): 5 to 8 times faster on text and JSON and 12 times faster on templates in pure Python; 9 to 17 times and 18 times with the Rust core.
- **`@threaded` handlers**, the kind that talk to a database, do 53,000 to 74,000 requests per second before the database's own time.
- **PostgreSQL:** Hayabusa running raw SQL on psycopg is first on all three query routes (18,785 single-row reads per second against 15,249 for the fastest other framework). Its ORM does 4 to 5 times the work of Django's ORM and is ahead of the stacks that use asyncpg or psycopg directly, with no ORM.
- **WebSockets:** Hayabusa echoes the most messages (219,410 per second against 192,954 for aiohttp). Broadcasting to rooms of 16 it delivers 1,213,012 messages per second with one worker, second to socketify (1,340,998), and 1,565,764 with two workers.
- **The Rust core matters for small HTTP responses only.** It roughly doubles the text and JSON routes and adds 50% on the template route, no consistent gain on the PostgreSQL routes and nothing on WebSockets.

## HTTP routes

### Results

Requests per second (median of three runs) and 99th-percentile latency in milliseconds for text / JSON / HTML. Sorted by the HTML column.

| Framework | Server | text | json | html (template) | p99 ms |
|---|---|---:|---:|---:|---|
| **hayabusa + Rust core + orjson** | built in | 232,827 | 217,568 | 78,565 | 0.8 / 0.9 / 1.6 |
| **hayabusa + Rust core** | built in | 225,228 | 193,274 | 77,657 | 1.0 / 1.3 / 2.3 |
| **hayabusa, `@threaded` handlers** | built in | 66,860 | 74,249 | 52,539 | 3.5 / 2.5 / 2.6 |
| **hayabusa + orjson** | built in | 105,638 | 104,622 | 51,355 | 1.5 / 1.7 / 2.6 |
| **hayabusa** | built in | 108,912 | 103,297 | 51,105 | 1.6 / 1.4 / 2.7 |
| socketify | built in (C++) | 140,332 | 102,513 | 29,559 | 1.1 / 1.4 / 3.9 |
| blacksheep | uvicorn | 80,182 | 66,946 | 28,490 | 2.0 / 2.5 / 5.0 |
| aiohttp | gunicorn uvloop worker | 64,936 | 59,099 | 27,524 | 2.7 / 2.5 / 4.8 |
| blacksheep | granian | 51,134 | 48,254 | 26,388 | 3.2 / 3.6 / 5.6 |
| starlette | uvicorn | 69,494 | 51,472 | 26,304 | 2.2 / 5.7 / 5.7 |
| sanic | built in | 61,117 | 56,870 | 25,999 | 2.7 / 2.5 / 5.0 |
| starlette | granian | 46,410 | 41,439 | 23,714 | 3.1 / 3.8 / 6.6 |
| robyn | built in (Rust) | 38,373 | 37,749 | 20,260 | 3.0 / 3.3 / 5.1 |
| litestar | uvicorn | 37,932 | 33,638 | 20,256 | 3.9 / 3.8 / 6.5 |
| falcon | granian | 91,467 | 74,465 | 19,757 | 5.0 / 9.1 / 22.7 |
| bottle | granian | 58,772 | 67,900 | 16,323 | 12.3 / 9.9 / 19.4 |
| litestar | granian | 34,642 | 32,969 | 16,038 | 4.5 / 4.9 / 8.5 |
| fastapi | uvicorn | 24,768 | 23,129 | 15,937 | 6.3 / 6.4 / 7.9 |
| fastapi | granian | 24,233 | 21,412 | 14,344 | 5.7 / 7.0 / 9.6 |
| flask | granian | 18,342 | 13,682 | 12,422 | 21.4 / 24.2 / 27.7 |
| falcon | gunicorn gthread | 15,921 | 14,310 | 10,959 | 28.5 / 33.8 / 43.0 |
| bottle | gunicorn gthread | 12,572 | 13,859 | 9,397 | 38.4 / 34.4 / 45.7 |
| tornado | built in | 12,733 | 11,909 | 9,380 | 7.2 / 8.9 / 17.3 |
| flask | gunicorn gthread | 8,667 | 9,145 | 7,579 | 48.7 / 43.7 / 52.9 |
| django | granian | 13,559 | 21,824 | 4,246 | 23.5 / 7.8 / 42.3 |
| django | gunicorn gthread | 9,252 | 8,706 | 2,826 | 47.0 / 49.7 / 103.5 |

For scale, Node.js 22 with its built-in `http` module and two `cluster` workers did about 132,000 / 125,000 / 74,000 in an earlier run of this harness on another virtual machine of the same kind (`bench/xlang/node-cluster.js`).

The `@threaded` row beats the inline pure-Python row on the template route. Rendering then runs on a pool thread while the event loop reads and writes sockets, and those system calls do not hold the interpreter lock.

### How close to the limit

`bench/python/limit.py` measures the most requests per second this harness can count, and how close Hayabusa with the Rust core comes to it. It serves the exact bytes Hayabusa sends from `bench/python/ceiling.c`, a C server that does no HTTP or framework work at all, under the same pinning and `wrk` settings. One run, on the machine of the table above, right after it:

| Route | hayabusa + Rust core | ceiling | hayabusa / ceiling | CPU busy at the ceiling, server / `wrk` | Python per request | C server busy for as long as that Python | 5 × hayabusa |
|---|---:|---:|---:|---|---:|---:|---:|
| `/text` | 230,012 | 315,806 | 72% | 98% 97% / 98% 97% | 1.1 µs | 315,806 | 1,150,060 |
| `/json` | 216,955 | 307,346 | 70% | 96% 96% / 97% 97% | 1.3 µs | 307,346 | 1,084,775 |
| `/html` | 81,012 | 296,580 | 27% | 88% 92% / 97% 99% | 7.2 µs | 131,514 | 405,060 |

- **The ceiling is the load generator.** At about 300,000 requests per second the two CPUs that run `wrk` are fully busy, whatever the server does. No server can show more than that here, so on `/text` and `/json` Hayabusa can still gain at most 37% and 42%.
- **On `/html` the limit is Python.** Rendering the 20-row template takes 7.2 µs of Python per request. A C server that only waits that long per request does 131,514, so no server that runs this template in Python can do more on two cores. Below that, the gap is the event loop and the cold caches of a busy server.
- **Five times the throughput is out of reach on every route.** It is above the ceiling on all three.

The same session measured the Rust-core rows before and after the changes that made the request path shorter (fewer calls per request, a JSON encoder built once, templates compiled to functions): 163,377 → 225,228 on `/text`, 127,816 → 193,274 on `/json`, and 54,793 → 77,657 on `/html`; the last step on `/html`, 64,435 → 77,657, is the Rust core's `escape()` for template values. Without the core: 96,498 → 108,912, 78,817 → 103,297, and 45,498 → 51,105.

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
- Every server runs 2 worker processes pinned to CPUs 0 and 1. The load generator, `wrk` 4.2 with 2 threads and 64 keep-alive connections, is pinned to CPUs 2 and 3.
- Each route gets a 1-second warm-up, then three 4-second runs. The table shows the median.
- Before a server is measured, each response body is checked. A server that answers wrongly counts as failed, not as fast. No run reported an error status or a socket error.
- Access logs are off everywhere, and log levels are set to errors only.
- The `hayabusa` rows without "Rust core" run with the core switched off, and those without "orjson" on an interpreter that does not have it. The plain `hayabusa` row is therefore what the zero-dependency install does.

Versions: Django 6.1.4, Flask 3.1.3, Falcon 4.4.0, Bottle 0.13.5, FastAPI 0.167.0, Starlette 1.10.0, Litestar 2.25.0, BlackSheep 2.6.4, Sanic 25.12.1, aiohttp 3.14.5, Tornado 6.6.2, Robyn 0.88.0, socketify 0.0.31, gunicorn 27.0.1, uvicorn 0.56.0 (with uvloop 0.22.1 and httptools 0.9.0), granian 2.8.10, Jinja2 3.1.6, orjson 3.13.0. The Rust core was built with Rust 1.97 and PyO3 0.30.

Servers: WSGI frameworks run on gunicorn (threaded workers, 8 threads each) and on granian. ASGI frameworks run on uvicorn (uvloop and httptools) and on granian. Frameworks that ship a server use it.

## PostgreSQL

Requests per second (median of three runs) and 99th-percentile latency in milliseconds for three routes that each run one query against PostgreSQL 16. Sorted by `/db/one`.

| Stack | Server | /db/one | /db/many | /db/update | p99 ms |
|---|---|---:|---:|---:|---|
| **hayabusa, raw SQL** | built in | 18,785 | 15,637 | 19,004 | 8.6 / 9.8 / 11.8 |
| **hayabusa ORM + Rust core** | built in | 18,552 | 13,702 | 17,071 | 8.8 / 8.8 / 12.9 |
| **hayabusa ORM** | built in | 17,192 | 13,698 | 17,042 | 10.7 / 9.6 / 10.7 |
| aiohttp + asyncpg | gunicorn uvloop worker | 15,249 | 9,167 | 15,221 | 6.9 / 13.3 / 9.2 |
| sanic + asyncpg | built in | 15,130 | 12,666 | 14,967 | 6.9 / 9.2 / 8.7 |
| blacksheep + asyncpg | uvicorn | 14,822 | 11,894 | 14,875 | 8.7 / 8.9 / 9.3 |
| starlette + asyncpg | uvicorn | 14,741 | 11,585 | 14,737 | 7.5 / 9.1 / 9.7 |
| falcon + psycopg | granian | 14,468 | 11,965 | 15,487 | 17.9 / 19.3 / 16.5 |
| **hayabusa ORM, default 64 threads** | built in | 13,061 | 10,734 | 8,013 | 17.4 / 17.5 / 19.6 |
| fastapi + asyncpg | uvicorn | 9,284 | 5,674 | 8,763 | 10.8 / 18.2 / 19.3 |
| falcon + psycopg | gunicorn gthread | 5,242 | 2,674 | 7,173 | 42.4 / 73.3 / 24.4 |
| django ORM | granian | 3,545 | 2,678 | 4,298 | 56.0 / 61.2 / 41.0 |
| fastapi + SQLAlchemy async ORM | uvicorn | 2,478 | 1,744 | 1,758 | 52.2 / 79.5 / 98.1 |
| flask + SQLAlchemy ORM | granian | 2,468 | 1,990 | 2,036 | 50.5 / 67.7 / 74.1 |
| django ORM | gunicorn gthread | 2,313 | 1,285 | 2,824 | 77.2 / 151.5 / 77.0 |
| flask + SQLAlchemy ORM | gunicorn gthread | 1,621 | 942 | 922 | 120.0 / 189.5 / 202.3 |

Hayabusa's handlers are `@threaded` here, as every handler that queries a database should be.

- **Hayabusa's ORM** is ahead of every stack that uses a driver directly, with no ORM, on all three routes: 17,192 single-row reads against 14,468 to 15,249 for the five fastest of them. Repeated queries of one shape reuse their SQL text, so the ORM adds little to a read.
- **Against the other ORMs** it is 4 to 5 times faster than Django's ORM on granian, and 7 to 10 times faster than SQLAlchemy's ORM under Flask on granian or under FastAPI.
- **Hayabusa running raw SQL without the ORM** is first on all three routes. It uses psycopg, as the Falcon rows do.
- **The Rust core** row is 8% ahead of the plain ORM row on single-row reads here and level on the other two routes; in earlier runs it was 16% and 2% ahead. That is the noise of this machine, not the core: the same code moved by as much between runs. The core only removes HTTP parsing, which is a small part of a request that runs a query.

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
- In Hayabusa's runs in an earlier round the web workers were the limit, not the database: CPUs 0 and 1 were fully used while the two that PostgreSQL shares with `wrk` were about half idle.
- The table is vacuumed before each stack, so the updates of one stack do not slow the next one down.
- **Connections.** Every other stack may open 32 database connections per worker, and gunicorn and granian run 32 threads per worker. Hayabusa runs 8 pool threads per worker, each with one connection. Both settings were chosen from short trial runs. In an earlier run the others did the same or better with 32 than with 8 (Starlette on asyncpg: 20,000 against 16,700 requests per second on `/db/one`); that trial was not repeated. Hayabusa does better with 8 than with 32 (raw SQL: 20,925 against 17,740 on `/db/one`, and 21,164 against 12,835 on `/db/update`). The row "default 64 threads" shows Hayabusa without that tuning. [Concurrency](concurrency.md#how-many-threads) explains the effect.

Versions: asyncpg 0.32.0, psycopg 3.3.10 (binary) with psycopg-pool 3.3.4, SQLAlchemy 2.1.10.

## WebSockets

Messages per second (median of three runs) and 99th-percentile latency in milliseconds. Sorted by the echo column.

| Framework | Server | echo, 2 workers | p99 ms | room of 16, 1 worker | p99 ms |
|---|---|---:|---:|---:|---:|
| **hayabusa** | built in | 219,410 | 0.7 | 1,213,012 | 1.7 |
| aiohttp | gunicorn uvloop worker | 192,954 | 0.9 | 738,012 | 2.9 |
| socketify | built in (C++) | 121,210 | 1.2 | 1,340,998 | 1.7 |
| litestar | uvicorn | 107,452 | 1.6 | 294,144 | 6.5 |
| blacksheep | uvicorn | 91,320 | 1.8 | 325,691 | 5.9 |
| starlette | uvicorn | 89,669 | 1.9 | 299,594 | 6.4 |
| fastapi | uvicorn | 86,082 | 1.9 | 298,693 | 6.4 |
| sanic | built in | 52,835 | 2.7 | 169,401 | 10.2 |
| tornado | built in | 38,187 | 41.3 | 25,826 (212 late) | 3.1 |
| django channels | uvicorn | 20,489 | 8.3 | 7,182 | 200.9 |

Hayabusa with the room spread over **2 workers** delivered 1,565,764 messages per second (p99 1.6 ms). The other frameworks keep rooms in the memory of one process, so two workers would need a broker such as Redis between them; Hayabusa relays between its own workers.

- **Echo:** Hayabusa is first, ahead of aiohttp and socketify.
- **Room:** with one worker Hayabusa is second to socketify, whose publish/subscribe runs in C++, and ahead of the rest by a factor of 1.6 or more.
- **Tornado** delivered every message, but unevenly: under this load it served a few connections again and again while others waited. "(212 late)" counts the messages that took longer than 2 seconds to come back, over the three runs.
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
- The Rust core plays a small part: Hayabusa's row uses its `unmask` for incoming frames, and nothing else of it, because WebSocket traffic does not pass through its HTTP fast path. In the run before `unmask` was added to the core the row did 200,977 and 1,166,888, which is within the noise of this machine.
- Echo numbers vary more between runs than the HTTP numbers do. FastAPI and Starlette run the same WebSocket code and differed by more than 20% in an earlier run. Treat differences below a quarter as noise.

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
