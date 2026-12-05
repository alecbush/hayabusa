# Benchmarks

These numbers compare Hayabusa with 13 other Python web frameworks on three small routes. They come from one run on one machine, on a shared virtual machine whose speed changes from hour to hour (an earlier run of the same harness was about 20% slower across the board). Compare rows with each other, not with numbers from elsewhere. Treat them as a ranking for this workload, not as a promise for yours, and rerun them on your own hardware: `python bench/python/run.py`.

## Summary

- **With the [Rust core](rust-core.md):** Hayabusa is the fastest framework measured on all three routes: 219,178 requests per second on plain text, 163,823 on JSON and 61,845 on the template route. The next best are socketify (165,933 text, 111,722 JSON) and Falcon on granian (41,910 template).
- **Pure Python, no dependencies:** Hayabusa is still first on the template route (51,868). On plain text (136,101) it is second to socketify, a binding to the C++ uWebSockets server. On JSON (102,584) it is second to socketify too, and first with `orjson` installed (124,077).
- **Against Django** (which ran without any middleware): about 4 to 5 times faster on text and JSON and 10 times faster on templates in pure Python; about 6 to 8 times and 12 times with the Rust core.
- **`@threaded` handlers** cost a thread hand-off: 42,000 to 59,000 requests per second. That is the number to expect for handlers that talk to a database, before the database's own time. The Rust core does not change it.

## Results

Requests per second (median of three runs) and 99th-percentile latency in milliseconds for text / JSON / HTML. Sorted by the HTML column.

| Framework | Server | text | json | html (template) | p99 ms |
|---|---|---:|---:|---:|---|
| **hayabusa + Rust core** | built in | 219,178 | 163,823 | 61,845 | 0.7 / 0.8 / 1.9 |
| **hayabusa + Rust core + orjson** | built in | 217,314 | 199,259 | 59,281 | 0.7 / 0.8 / 2.1 |
| **hayabusa + orjson** | built in | 122,829 | 124,077 | 52,775 | 1.2 / 1.4 / 2.3 |
| **hayabusa** | built in | 136,101 | 102,584 | 51,868 | 1.2 / 1.4 / 2.4 |
| **hayabusa, `@threaded` handlers** | built in | 58,940 | 55,100 | 42,051 | 2.7 / 3.4 / 3.0 |
| falcon | granian | 81,079 | 92,566 | 41,910 | 6.8 / 6.8 / 3.0 |
| blacksheep | uvicorn | 100,882 | 84,893 | 36,850 | 1.4 / 1.6 / 3.6 |
| socketify | built in (C++) | 165,933 | 111,722 | 35,081 | 0.9 / 1.1 / 2.9 |
| blacksheep | granian | 58,191 | 53,149 | 35,043 | 2.2 / 2.4 / 4.1 |
| starlette | uvicorn | 86,387 | 72,808 | 33,464 | 1.6 / 2.1 / 3.7 |
| aiohttp | gunicorn uvloop worker | 80,594 | 71,413 | 33,250 | 1.6 / 1.9 / 3.9 |
| sanic | built in | 73,920 | 68,896 | 30,910 | 2.0 / 2.0 / 4.6 |
| starlette | granian | 51,654 | 48,048 | 29,861 | 2.5 / 2.7 / 5.0 |
| bottle | granian | 91,426 | 79,918 | 28,093 | 5.3 / 11.3 / 17.0 |
| litestar | uvicorn | 46,864 | 46,870 | 25,174 | 2.9 / 2.9 / 5.2 |
| robyn | built in (Rust) | 45,428 | 46,234 | 24,153 | 2.1 / 2.1 / 4.5 |
| litestar | granian | 40,974 | 38,810 | 22,342 | 3.5 / 4.0 / 6.4 |
| fastapi | uvicorn | 24,076 | 23,193 | 17,335 | 6.0 / 5.9 / 7.6 |
| fastapi | granian | 22,227 | 20,624 | 14,596 | 6.4 / 6.7 / 9.4 |
| falcon | gunicorn gthread | 19,940 | 17,623 | 14,461 | 22.8 / 29.1 / 36.8 |
| bottle | gunicorn gthread | 18,322 | 18,355 | 14,239 | 24.9 / 23.9 / 33.5 |
| flask | granian | 17,478 | 16,746 | 12,588 | 18.4 / 19.1 / 24.7 |
| tornado | built in | 15,315 | 14,656 | 11,591 | 6.2 / 6.5 / 8.8 |
| flask | gunicorn gthread | 12,248 | 11,868 | 9,090 | 39.8 / 42.0 / 50.4 |
| django | granian | 28,235 | 25,492 | 5,229 | 14.5 / 17.9 / 69.4 |
| django | gunicorn gthread | 11,952 | 10,798 | 3,905 | 38.6 / 44.0 / 91.0 |

For scale, Node.js 22 with its built-in `http` module and two `cluster` workers, measured the same way on the same machine (`bench/xlang/node-cluster.js`), did about 132,000 / 125,000 / 74,000.

## What was measured

Every app serves the same three routes (`bench/python/common.py`):

| Route | Response |
|---|---|
| `/text` | `Hello, World!` |
| `/json` | `{"message": "Hello, World!"}`, serialized on every request |
| `/html` | a 20-row HTML table rendered from a template on every request, with escaping on |

Hayabusa renders with its own template engine. Django renders with Django templates. Every other framework renders the same template with Jinja2, compiled once at start.

## Method

- Machine: a 4-core virtual machine (Intel Xeon, 2.1 GHz), Linux 6.18, Python 3.13.18.
- Every server runs 2 worker processes pinned to CPUs 0 and 1. The load generator, `wrk` 4.1 with 2 threads and 64 keep-alive connections, is pinned to CPUs 2 and 3.
- Each route gets a 1-second warm-up, then three 4-second runs. The table shows the median.
- Before a server is measured, each response body is checked. A server that answers wrongly counts as failed, not as fast. No run reported an error status or a socket error.
- Access logs are off everywhere, and log levels are set to errors only.
- The `hayabusa` rows without "Rust core" run with the core switched off, and those without "orjson" on an interpreter that does not have it. The plain `hayabusa` row is therefore what the zero-dependency install does.

Versions: Django 6.1.4, Flask 3.1.3, Falcon 4.4.0, Bottle 0.13.5, FastAPI 0.165.1, Starlette 1.10.0, Litestar 2.25.0, BlackSheep 2.6.4, Sanic 25.12.1, aiohttp 3.14.5, Tornado 6.6.2, Robyn 0.88.0, socketify 0.0.31, gunicorn 27.0.1, uvicorn 0.55.0 (with uvloop 0.22.1 and httptools 0.9.0), granian 2.8.10, Jinja2 3.1.6, orjson 3.13.0. The Rust core was built with Rust 1.97 and PyO3 0.30.

Servers: WSGI frameworks run on gunicorn (threaded workers, 8 threads each) and on granian. ASGI frameworks run on uvicorn (uvloop and httptools) and on granian. Frameworks that ship a server use it.

## Caveats

- **These are small routes.** They measure the framework and its server: parsing, routing, building the response, writing it. A real handler spends most of its time in your code and your database, and the gap between frameworks shrinks accordingly.
- **Inline handlers are the fast path.** The top Hayabusa rows run handlers on the event loop, which is right for handlers that do not wait on anything. Handlers that query a database run `@threaded`; use that row for them.
- **Django ran with no middleware.** A default Django project runs seven middleware classes, so a real project is slower than the Django rows here. Hayabusa ran with no middleware either.
- **The load generator shares the machine.** It runs on separate cores, but it shares memory bandwidth and the kernel's loopback path with the servers. Absolute numbers on bare metal with a separate client machine will differ.
- **Two workers only.** Scaling with core count was not measured here.
- **One run.** Variation between runs on this machine was a few percent. Differences smaller than that mean nothing.
- **socketify and Robyn are not pure Python.** Their servers are C++ and Rust, and granian is Rust. Hayabusa's server is Python on top of the standard library, which is why it installs anywhere Python does; its Rust core is optional and takes over only the read, parse and write of simple requests.

## Reproduce

```bash
python -m venv bench-env
bench-env/bin/pip install -r bench/python/requirements.txt orjson
bench-env/bin/pip install -e . ./core          # ./core is the Rust core; it needs a Rust toolchain
PY=bench-env/bin/python python bench/python/run.py            # everything
PY=bench-env/bin/python python bench/python/run.py hayabusa django   # only the names given
```

`wrk` and `taskset` must be installed, so the harness needs Linux. Results print as a table and are saved to `bench/python/results.json`.
