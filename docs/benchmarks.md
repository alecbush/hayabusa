# Benchmarks

These numbers compare Hayabusa with 13 other Python web frameworks on three small routes. They come from one run on one machine. Treat them as a ranking for this workload, not as a promise for yours, and rerun them on your own hardware: `python bench/python/run.py`.

## Summary

- **Template rendering:** Hayabusa is the fastest framework measured: 45,540 requests per second, against 28,910 for the next best (socketify with Jinja2).
- **JSON:** with `orjson` installed, Hayabusa is the fastest measured: 108,770, against 97,526 for socketify. With only the standard library it does 89,425 and is second.
- **Plain text:** Hayabusa is second with 109,794. socketify, a Python binding to the C++ uWebSockets server, is first with 138,956. Hayabusa is the fastest framework whose server is written in Python.
- **Against Django** (which ran without any middleware): 7 times faster on text and JSON, 14 times faster on the template route.
- **`@threaded` handlers** cost a thread hand-off: 30,000 to 43,000 requests per second. That is the number to expect for handlers that talk to a database, before the database's own time.

## Results

Requests per second (median of three runs) and 99th-percentile latency in milliseconds for text / JSON / HTML. Sorted by the HTML column.

| Framework | Server | text | json | html (template) | p99 ms |
|---|---|---:|---:|---:|---|
| **hayabusa** | built in | 109,794 | 89,425 | 45,540 | 3.1 / 1.9 / 3.1 |
| **hayabusa + orjson** | built in | 106,136 | 108,770 | 43,127 | 3.1 / 1.4 / 3.5 |
| **hayabusa, `@threaded` handlers** | built in | 38,835 | 43,428 | 30,318 | 6.4 / 4.4 / 7.9 |
| socketify | built in (C++) | 138,956 | 97,526 | 28,910 | 1.1 / 2.1 / 3.7 |
| blacksheep | uvicorn | 75,741 | 72,345 | 28,331 | 2.5 / 2.2 / 5.2 |
| aiohttp | gunicorn uvloop worker | 70,293 | 58,554 | 27,289 | 1.9 / 2.5 / 5.4 |
| sanic | built in | 60,666 | 56,922 | 27,255 | 2.5 / 2.5 / 5.4 |
| blacksheep | granian | 53,153 | 47,282 | 26,333 | 2.7 / 3.1 / 6.6 |
| starlette | uvicorn | 69,193 | 59,733 | 26,324 | 2.0 / 2.6 / 5.9 |
| starlette | granian | 47,585 | 41,311 | 23,405 | 3.1 / 3.5 / 8.0 |
| litestar | uvicorn | 39,518 | 37,462 | 20,098 | 4.0 / 4.0 / 6.9 |
| robyn | built in (Rust) | 38,614 | 38,635 | 20,089 | 2.6 / 2.5 / 6.1 |
| falcon | granian | 62,327 | 51,002 | 17,423 | 8.6 / 12.4 / 20.9 |
| bottle | granian | 53,110 | 51,232 | 17,274 | 16.2 / 16.2 / 21.9 |
| litestar | granian | 35,492 | 31,939 | 16,910 | 4.3 / 5.1 / 9.3 |
| fastapi | uvicorn | 19,618 | 17,726 | 12,776 | 6.6 / 8.0 / 12.3 |
| fastapi | granian | 16,840 | 15,050 | 11,919 | 9.7 / 12.1 / 11.1 |
| falcon | gunicorn gthread | 16,448 | 14,373 | 10,728 | 30.5 / 32.1 / 40.0 |
| bottle | gunicorn gthread | 14,214 | 12,153 | 10,031 | 34.1 / 41.1 / 48.5 |
| tornado | built in | 11,821 | 12,418 | 9,958 | 8.4 / 9.2 / 11.2 |
| flask | granian | 13,517 | 12,858 | 9,575 | 24.8 / 25.4 / 33.6 |
| flask | gunicorn gthread | 9,227 | 7,815 | 5,748 | 47.0 / 53.4 / 68.2 |
| django | gunicorn gthread | 9,437 | 8,925 | 3,245 | 46.6 / 48.1 / 95.0 |
| django | granian | 15,001 | 13,098 | 3,106 | 24.2 / 26.5 / 100.6 |

For scale, Node.js 22 with its built-in `http` module and two `cluster` workers, measured the same way on the same machine (`bench/xlang/node-cluster.js`), did about 110,000 / 104,000 / 57,000.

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
- The plain `hayabusa` rows run on an interpreter with no third-party packages, so they show what the zero-dependency install does.

Versions: Django 6.1.4, Flask 3.1.3, Falcon 4.4.0, Bottle 0.13.5, FastAPI 0.165.1, Starlette 1.10.0, Litestar 2.25.0, BlackSheep 2.6.4, Sanic 25.12.1, aiohttp 3.14.5, Tornado 6.6.2, Robyn 0.88.0, socketify 0.0.31, gunicorn 27.0.1, uvicorn 0.55.0 (with uvloop 0.22.1 and httptools 0.9.0), granian 2.8.10, Jinja2 3.1.6, orjson 3.13.0.

Servers: WSGI frameworks run on gunicorn (threaded workers, 8 threads each) and on granian. ASGI frameworks run on uvicorn (uvloop and httptools) and on granian. Frameworks that ship a server use it.

## Caveats

- **These are small routes.** They measure the framework and its server: parsing, routing, building the response, writing it. A real handler spends most of its time in your code and your database, and the gap between frameworks shrinks accordingly.
- **Inline handlers are the fast path.** The top Hayabusa rows run handlers on the event loop, which is right for handlers that do not wait on anything. Handlers that query a database run `@threaded`; use that row for them.
- **Django ran with no middleware.** A default Django project runs seven middleware classes, so a real project is slower than the Django rows here. Hayabusa ran with no middleware either.
- **The load generator shares the machine.** It runs on separate cores, but it shares memory bandwidth and the kernel's loopback path with the servers. Absolute numbers on bare metal with a separate client machine will differ.
- **Two workers only.** Scaling with core count was not measured here.
- **One run.** Variation between runs on this machine was a few percent. Differences smaller than that mean nothing.
- **socketify and Robyn are not pure Python.** Their servers are C++ and Rust. Hayabusa's server is Python on top of the standard library, which is why it installs anywhere Python does.

## Reproduce

```bash
python -m venv bench-env
bench-env/bin/pip install -r bench/python/requirements.txt orjson
bench-env/bin/pip install -e .
PY=bench-env/bin/python python bench/python/run.py            # everything
PY=bench-env/bin/python python bench/python/run.py hayabusa django   # only the names given
```

`wrk` and `taskset` must be installed, so the harness needs Linux. Results print as a table and are saved to `bench/python/results.json`.
