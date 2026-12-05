# fastframe

A fast synchronous Python web stack with no runtime dependencies. You need only Python 3.10 or newer; everything was tested on 3.13.

| File | What it is |
|---|---|
| `fastframe2.py` | HTTP/1.1 server and framework with a Hono-style API: routing, middleware, streaming, WebSockets with cross-worker pub/sub, and a pre-fork worker model |
| `fastdb.py` | Postgres client written against the wire protocol, with SCRAM/md5 auth, TLS, query timeouts and reconnect |
| `orm.py` | ORM with a Django-like API for Postgres, SQLite, MySQL, SQL Server and Oracle, including migrations |
| `fastview.py` | Next.js-style server rendering plus single-page-app components in pure Python, so the same code runs in the browser through Pyodide (WebAssembly) |
| `tpl.py` | Small template engine (`{{ }}`, `{% for/if %}`) |

Linux and macOS use one SO_REUSEPORT socket per worker. Windows uses spawned workers that share one socket. On both, `python app.py` is the whole deployment: no WSGI server or uvicorn is involved.

## Quick start

```bash
unzip fastframe.zip && cd fastframe
python3 demo_server.py          # fastview SSR + SPA demo     -> http://localhost:3000/
python3 chat.py                 # WebSocket chat rooms        -> http://localhost:3000/
python3 example_orm.py          # REST API on SQLite (app.db) -> http://localhost:3000/books
```

On Windows, run the same commands with `python` in place of `python3`.

## Hello world

```python
from fastframe2 import Hono

app = Hono()
app.get("/", lambda c: c.text("Hello"))

@app.get("/users/:id{[0-9]+}")
def user(c):
    return c.json({"id": int(c.req.param("id"))})

@app.use("/api/*")
def auth(c, next):
    if c.req.header("authorization") != "Bearer secret":
        return c.json({"error": "unauthorized"}, 401)
    return next()

if __name__ == "__main__":
    app.listen(port=3000)        # workers default to the CPU count allowed by the container (min 2)
```

The context API follows Hono:
- **Request:** `c.req.param/query/header/json/text/parseBody`.
- **Response:** `c.text/json/html/body/stream/redirect`, `c.header`, `c.status`.
- **Per-request values:** `c.set/get`.
- **Errors and fallbacks:** `HTTPException`, `app.notFound`, `app.onError`.
- **In-process testing:** `app.request(path)` runs a request without a socket.

Handlers are synchronous. Keep them quick, or use `c.stream`: its generators run on a thread pool.

## Database

```python
import orm
orm.connect("sqlite:///app.db")            # or postgresql://user:pass@host/db, mysql://..., mssql://..., oracle://...

class Book(orm.Model):
    title = orm.Text(max_length=200, index=True)
    price = orm.Decimal(10, 2)

orm.migrate([Book])                        # additive; use orm.Migration for renames and drops
Book.objects.filter(title__icontains="py").order_by("-price")[:20]
```

Postgres and SQLite need no extra packages. MySQL needs `pymysql`, SQL Server needs `pyodbc`, and Oracle needs `oracledb`.

## WebSockets

```python
from fastframe2 import upgradeWebSocket

@app.get("/ws/:room")
@upgradeWebSocket
def ws(c):
    room = c.req.param("room")
    return {"onOpen":    lambda e, ws: ws.subscribe(room),
            "onMessage": lambda e, ws: app.publish(room, e.data)}   # reaches clients on every worker
```

- **Origin check:** browsers on other sites are refused by default. Pass `origins=[...]` to allow them.
- **Callbacks:** they run on the event loop. Send slow work to a thread; `ws.send()` is thread-safe.

## fastview (SSR + SPA)

Put components in a shared module (`demo_ui.py`) and keep server-only code in loaders (`demo_server.py`):

```python
# demo_ui.py: runs on the server AND in the browser; import nothing server-only here
from fastview import App, el, Link, use_state
ui = App()

@ui.page("/items/:id", title=lambda d: d["name"])
def Item(data, params):
    n, set_n = use_state(0)
    return el.div(el.h1(data["name"]),
                  el.button(f"clicked {n}", on_click=lambda e: set_n(n + 1)),
                  Link("back", href="/items"))

# demo_server.py
@ui.loader("/items/:id")
def load(params, query):
    return {"name": f"item {params['id']}"}             # any JSON-able dict (DB queries go here)

fastview.mount(app, ui, "demo_ui")
```

**On the server:**
- Every page is rendered on the server.
- `revalidate=N` caches a page for N seconds.
- A page with no loader and no URL parameters is rendered once per worker.

**In the browser:**
- Pyodide loads from the jsdelivr CDN, about 10 MB on first visit, then takes over the server HTML.
- `Link` switches pages by fetching only the page's data, and it prefetches that data on hover.
- `fastview.mount(..., client=False)` serves plain server-rendered HTML with no Pyodide.

**Limitations:** no SVG elements yet. During server rendering, a component receives `children` as HTML strings, not element objects.

## Configuration

| Setting | Default |
|---|---|
| `WEB_CONCURRENCY` env, or `listen(workers=N)` | CPUs in the container quota, min 2 |
| `listen(idle_timeout=, request_timeout=, write_timeout=, max_conn=, grace=)` | production-safe values |
| `listen(access_log=True)` | off |
| `listen(max_buffered=)` per-worker body budget | 16 MB; beyond it requests get 503 |
| `listen(ws_ping=, ws_max_pending=)` | 20 s, 4 MB |

SIGTERM, SIGINT and Ctrl-Break drain in-flight requests, then the server exits. A worker that crashes is restarted.

## Docker

```bash
docker build -f deploy/Dockerfile -t fastframe .
docker run -p 3000:3000 --cpus 1 -m 256m fastframe                 # fastview demo
docker run -p 3000:3000 -e APP=chat.py fastframe                   # any app file
PGPASSWORD=change-me docker compose -f deploy/compose.yml up --build   # ORM app + Postgres
```

Put nginx or Caddy in front for TLS. The server speaks plain HTTP/1.1 only.

## Tests

```bash
pip install -r requirements-dev.txt
python3 test_fastview.py        # fastview, fake DOM (no deps)
python3 test_ws.py              # WebSockets (interop test uses node if installed)
python3 test_orm.py             # ORM on SQLite; Postgres cases need a server on 127.0.0.1:5433
python3 test_ff2.py             # framework; Postgres cases need 127.0.0.1:5433 (users in the file)
python3 fuzz_parser.py          # HTTP parser vs h11
python3 soak.py                 # mixed hostile traffic
```

## Benchmarks

Measured on a 2-core Linux VM, with 2 workers per server and the load generator on the same cores. Expect different numbers on your hardware.

| | fastframe2 | Starlette | Go net/http | Node http |
|---|---|---|---|---|
| text | 98k req/s | 13.6k | 72.7k | 86.5k |
| json | 106k | 15.5k | 77.2k | 89.4k |
| html (template) | 56k | 11.2k | 18.0k | 66.8k |

| fastview SSR | fastview | React 19 SSR on Node |
|---|---|---|
| 20-row page, rendered every request | 15.7k | 19.4k |
| static page | 93.4k | 54.7k |
| same page with `revalidate=1` | 84.6k | — |

Chat on WebSockets: 160k messages delivered per second at p99 14 ms, peaking at 317k/s, with no messages lost.

To reproduce:
- **Install:** `pip install -r requirements-dev.txt`. Build the Go server with `cd xlang/gonethttp && go build`, and install React with `npm i react react-dom` (or point `REACT_DIR` at an existing `node_modules`).
- **Run:**

```bash
bash bench_final.sh     # text/json/html vs Starlette, Node, Go
bash bench_fv.sh        # fastview SSR vs React
bash chat_bench.sh      # WebSocket chat
```

Some benchmark routes in `bench_ff2.py` and `bench_starlette.py` query a Postgres server on :5433. The text, JSON and HTML routes don't need it.

## Known limits

- **Not supported:** HTTP/2 and TLS termination (use a reverse proxy).
- **Pub/sub reach:** WebSocket pub/sub only reaches workers on one machine. Use Redis or NATS between machines.
- **Untested:** fastview has not run in real Pyodide. Its browser path is tested against a fake DOM.
- **Windows:** the Windows path is tested on Linux only. Connections may spread unevenly across workers on Windows.
