<p align="center">
  <img src="assets/logo.svg" width="128" height="128" alt="Hayabusa logo: a peregrine falcon in a dive">
</p>

<h1 align="center">Hayabusa</h1>

<p align="center"><strong>The fast synchronous Python web framework.</strong><br>
Routing, middleware, an ORM, templates, WebSockets and a production server.<br>
Pure Python with no dependencies, and an optional Rust core.</p>

---

Hayabusa (隼) is the peregrine falcon, the fastest animal on Earth.

```python
from hayabusa import Hayabusa

app = Hayabusa()


@app.get("/")
def index(c):
    return c.text("Hello, world")


@app.get("/users/:id{[0-9]+}")
def user(c):
    return c.json({"id": int(c.req.param("id"))})


if __name__ == "__main__":
    app.listen()          # this is the production server
```

```bash
python app.py
```

## Why

- **Fast.** With its optional [Rust core](docs/rust-core.md), the fastest of the 14 Python frameworks measured on plain text, JSON and templates: 221,000 requests/s on plain text against 175,000 for the next best. In pure Python it is still first on templates and second on plain text. Running raw SQL it also leads the PostgreSQL benchmark, and it leads WebSocket echo and broadcasts 1.4 to 2 million WebSocket messages per second across 2 workers. See [Benchmarks](#benchmarks).
- **Synchronous.** No `async`, no `await`, no coloured functions. Handlers are plain functions and any blocking library works.
- **Complete.** Routing, middleware, templates, an ORM with migrations for PostgreSQL, MySQL and SQLite, typed schemas that validate requests and responses, sessions, CSRF protection, static files (ETag and Last-Modified caching, long caching for fingerprinted builds, byte ranges for video seeking and resumed downloads, precompressed `.br` and `.gz`, folder `index.html`, single-page app fallback), and WebSockets with publish/subscribe.
- **One process to deploy.** `python app.py` starts the pre-fork server. There is no gunicorn or uvicorn to install, configure and keep in step.
- **No dependencies.** Python 3.10+ on Linux, macOS or Windows. Database drivers other than SQLite's and the Rust core are extras you add when you need them.
- **Built to stay up.** Crashed and hung workers are replaced, slow clients time out, memory use is bounded, shutdown drains in-flight requests, and the HTTP parser is fuzzed against a reference implementation.

## Benchmarks

All numbers are from one 4-core VM with Python 3.13: servers on two CPUs with 2 worker processes unless a column says otherwise, the load generator on the other two. Each number is the median of three 4-second runs, and every response was checked before measuring. Higher is better; latency is the 99th percentile. Method and caveats: [docs/benchmarks.md](docs/benchmarks.md).

**Headlines:** 220,639 requests/s on plain text with the Rust core · 19,427 PostgreSQL reads/s · **2,022,428 WebSocket messages/s** broadcast across 2 workers.

### HTTP

Requests per second with `wrk` and 64 connections, for plain text, JSON, and a 20-row HTML table rendered from a template on every request. Sorted by plain text.

| Framework | Server | Plain text | JSON | HTML template | p99 ms (text / JSON / HTML) |
|---|---|---:|---:|---:|---|
| **Hayabusa + Rust core** | built in | **220,639** | 166,460 | **56,545** | 0.7 / 0.9 / 2.1 |
| **Hayabusa + Rust core + orjson** | built in | 219,846 | **200,891** | 54,763 | 0.7 / 0.8 / 2.0 |
| socketify | built in (C++) | 174,677 | 118,244 | 36,274 | 0.8 / 1.0 / 3.1 |
| **Hayabusa + orjson** | built in | 122,563 | 118,133 | 46,901 | 2.5 / 1.1 / 2.8 |
| **Hayabusa** (pure Python) | built in | 119,540 | 104,784 | 48,722 | 2.0 / 1.6 / 2.7 |
| BlackSheep | uvicorn | 97,267 | 78,050 | 33,709 | 1.7 / 2.1 / 3.8 |
| Falcon | granian | 90,396 | 81,680 | 37,544 | 6.0 / 7.7 / 12.1 |
| Starlette | uvicorn | 87,022 | 71,317 | 32,352 | 1.5 / 2.3 / 4.0 |
| aiohttp | gunicorn + uvloop | 85,501 | 76,124 | 33,474 | 1.5 / 1.8 / 3.9 |
| Bottle | granian | 85,453 | 92,998 | 36,345 | 1.7 / 1.4 / 4.8 |
| **Hayabusa, `@threaded` handlers** | built in | 85,380 | 85,923 | 53,624 | 2.5 / 1.5 / 2.3 |
| Sanic | built in | 79,201 | 70,647 | 32,369 | 1.7 / 1.9 / 3.9 |
| BlackSheep | granian | 59,064 | 51,870 | 34,006 | 2.4 / 2.2 / 4.6 |
| Starlette | granian | 54,401 | 51,960 | 30,882 | 2.6 / 2.8 / 4.9 |
| Litestar | uvicorn | 47,236 | 47,210 | 25,907 | 3.1 / 3.0 / 5.4 |
| Robyn | built in (Rust) | 46,693 | 45,008 | 24,298 | 2.0 / 2.0 / 4.1 |
| Litestar | granian | 42,955 | 43,566 | 21,324 | 3.3 / 3.1 / 7.0 |
| Django | granian | 29,714 | 17,937 | 4,444 | 5.0 / 20.0 / 78.1 |
| Flask | granian | 27,980 | 15,808 | 11,742 | 11.8 / 21.5 / 26.7 |
| FastAPI | uvicorn | 24,398 | 22,930 | 16,507 | 5.3 / 5.6 / 8.0 |
| FastAPI | granian | 20,426 | 19,966 | 14,125 | 7.6 / 7.2 / 8.5 |
| Falcon | gunicorn gthread | 20,102 | 18,519 | 13,560 | 21.6 / 25.5 / 38.6 |
| Bottle | gunicorn gthread | 18,240 | 16,107 | 12,831 | 26.4 / 35.3 / 43.2 |
| Tornado | built in | 15,659 | 14,823 | 12,109 | 6.0 / 10.8 / 12.6 |
| Flask | gunicorn gthread | 12,045 | 11,335 | 9,102 | 39.1 / 37.6 / 47.0 |
| Django | gunicorn gthread | 11,136 | 11,435 | 1,251 | 38.5 / 44.4 / 62.5 |

Hayabusa rows other than `@threaded` use inline handlers, the fast path. `@threaded` handlers, the kind that wait on a database, run on a thread pool. Django ran with no middleware.

### PostgreSQL

Requests per second for routes that each run one query against PostgreSQL 16: read one row by primary key, read 20 rows, update one row. Sorted by one-row reads.

| Stack | Server | One row | 20 rows | Update | p99 ms (one / 20 / update) |
|---|---|---:|---:|---:|---|
| **Hayabusa**, raw SQL, no ORM | built in | **19,427** | **13,844** | **18,483** | 10.0 / 10.7 / 11.3 |
| **Hayabusa ORM + Rust core** | built in | 17,134 | 10,881 | 17,116 | 9.6 / 12.2 / 12.6 |
| BlackSheep + asyncpg | uvicorn | 15,179 | 11,068 | 13,838 | 8.3 / 10.8 / 12.0 |
| **Hayabusa ORM** | built in | 14,810 | 10,435 | 13,455 | 11.6 / 15.6 / 12.2 |
| Sanic + asyncpg | built in | 14,107 | 11,801 | 13,992 | 9.4 / 10.4 / 11.3 |
| aiohttp + asyncpg | gunicorn + uvloop | 14,018 | 10,807 | 15,009 | 9.9 / 12.6 / 11.2 |
| Falcon + psycopg | granian | 13,761 | 10,997 | 15,474 | 21.0 / 20.8 / 18.2 |
| **Hayabusa ORM, default 64 threads** | built in | 13,687 | 8,837 | 8,899 | 14.0 / 20.2 / 20.6 |
| Starlette + asyncpg | uvicorn | 12,596 | 10,471 | 12,513 | 11.1 / 10.8 / 10.9 |
| FastAPI + asyncpg | uvicorn | 7,825 | 4,717 | 7,764 | 16.1 / 25.3 / 19.0 |
| Falcon + psycopg | gunicorn gthread | 3,381 | 3,191 | 2,950 | 73.0 / 71.9 / 65.7 |
| Django ORM | granian | 3,165 | 2,102 | 3,333 | 67.3 / 75.3 / 58.0 |
| Flask + SQLAlchemy ORM | granian | 2,137 | 1,668 | 1,714 | 86.5 / 87.0 / 95.9 |
| FastAPI + SQLAlchemy async ORM | uvicorn | 1,924 | 1,624 | 1,654 | 81.0 / 75.7 / 93.8 |
| Django ORM | gunicorn gthread | 1,551 | 1,201 | 1,279 | 140.9 / 163.3 / 141.2 |
| Flask + SQLAlchemy ORM | gunicorn gthread | 818 | 1,149 | 451 | 197.8 / 135.7 / 227.5 |

Hayabusa ran 8 pool threads per worker; the other stacks had up to 32 database connections per worker. Each side got the setting that did best in trial runs. Hayabusa and Falcon use psycopg. This table was measured later than the others, on a slower machine: compare rows within it.

#### On the cheapest VPS

The same three routes in Docker, with PostgreSQL 16 and the app sharing one CPU and about 1 GB of memory (384 MB for the database, 512 MB for the app), as on the smallest VPS plans. Both stacks ran 2 workers; each number is the median of three 10-second runs with 64 connections. Memory is the app container's after the load. Run it with `sh bench/lowspec/run.sh`.

| Stack | Server | One row | 20 rows | Update | p99 ms (one / 20 / update) | Memory |
|---|---|---:|---:|---:|---|---:|
| **Hayabusa ORM + Rust core** | built in | **9,072** | **5,821** | **3,720** | 15.3 / 23.4 / 37.1 | 61 MiB |
| Flask + SQLAlchemy ORM | gunicorn gthread | 747 | 753 | 919 | 214.1 / 373.8 / 140.4 | 136 MiB |

Flask with 2 × 4 threads or 3 sync workers measured the same (about 850 requests/s on one row). The load generator ran on the same machine, so these numbers leave out network latency and TLS.

### WebSockets

Messages per second with 64 connections sending 32-byte text messages. Echo: each connection sends a message and waits for it to come back. Room: the connections sit in rooms of 16, and every message must reach all 16 members.

| Framework | Server | Echo, 2 workers | Room of 16, 1 worker | Room of 16, 2 workers | p99 ms (echo / room 1w / room 2w) |
|---|---|---:|---:|---:|---|
| **Hayabusa** | built in | **262,385** | 1,408,635 | **2,022,428** | 0.5 / 1.3 / 1.0 |
| aiohttp | gunicorn + uvloop | 216,818 | 844,934 | needs a broker | 0.8 / 2.3 |
| socketify | built in (C++) | 148,965 | **1,494,028** | needs a broker | 0.8 / 1.3 |
| BlackSheep | uvicorn | 140,880 | 380,218 | needs a broker | 1.0 / 5.1 |
| FastAPI | uvicorn | 132,337 | 348,880 | needs a broker | 1.3 / 5.1 |
| Starlette | uvicorn | 107,041 | 374,420 | needs a broker | 1.6 / 4.8 |
| Litestar | uvicorn | 88,078 | 363,750 | needs a broker | 1.2 / 5.5 |
| Sanic | built in | 65,520 | 202,944 | needs a broker | 2.1 / 8.2 |
| Tornado | built in | 47,311 | 29,044 (293 late) | needs a broker | 37.0 / 2.3 |
| Django Channels | uvicorn | 14,432 | 9,318 | needs a broker | 6.5 / 133.2 |

Hayabusa relays published messages between its own workers, so a room spans every worker with no external service. The other frameworks keep rooms in one process's memory: spreading a room over two workers needs a broker such as Redis, which this benchmark did not set up. "Late" counts Tornado messages that took over 2 seconds to come back. Django Channels used its in-memory channel layer.

WebSocket numbers vary more between runs than HTTP numbers. This table is the fastest of three runs on similar 4-core machines; the other two measured Hayabusa's 2-worker room at 1,565,764 ([docs/benchmarks.md](docs/benchmarks.md#websockets)) and 1,449,797 messages per second, and its echo at 219,410 and 196,733.

The Rust core adds 59 to 85% on plain text and JSON, 16% on templates, no consistent gain on PostgreSQL routes, and nothing on WebSockets.

Reproduce with `python bench/python/run.py`, `run_db.py` and `run_ws.py`.

## A tour

### Routing and middleware

```python
from hayabusa import Hayabusa, HTTPException

app = Hayabusa()


@app.use("/api/*")
def auth(c, next):
    if c.req.header("authorization") != "Bearer " + TOKEN:
        raise HTTPException(401)
    return next()


@app.post("/api/notes")
def create(c):
    data = c.req.json()
    return c.json({"text": data["text"]}, 201)
```

### Blocking work: `@threaded`

Handlers run inline on the event loop, which is what makes them fast. A handler that waits on a database or another service is marked `@threaded` and runs on the worker's thread pool, so it never stalls other requests.

```python
from hayabusa import threaded

@app.get("/orders/:id")
@threaded
def order(c):
    return c.json(Order.get(id=int(c.req.param("id"))))
```

### ORM

```python
from decimal import Decimal
from hayabusa.db import Database, Model, col, migrate, ref

db = Database("postgresql://app:secret@db/app")  # or mysql://..., sqlite:///app.db

class Author(Model):
    name: str = col(max_length=100)

class Book(Model):
    title: str = col(max_length=200, index=True)
    price: Decimal = col(digits=10, places=2)
    author: Author = ref(backref="books")

db.bind(Author, Book)                                # these models use db
migrate(db.models)

Book.where(Book.price < 20, Book.author.name.icontains("ann")).include(Book.author).order(-Book.price).limit(10).all()
db.sql("SELECT title FROM books WHERE price < :max", max=20).all()      # native SQL, rows as dicts
```

### Schemas

Declare what a request must look like and what a response may contain. Bad input is answered with a 422 that names every wrong field.

```python
from hayabusa import schema

class NoteIn(schema.Schema):
    text: str = schema.field(min_length=1, max_length=500)
    tags: list[str] = []

class NoteOut(schema.Schema):
    id: int
    text: str

@app.post("/notes")
@threaded
def create_note(c):
    data = NoteIn.parse(c.req.json())           # 422 {"errors": {"text": "is required"}}
    note = Note.create(**data.to_dict())
    return c.json(NoteOut.dump(note), 201)      # only the declared fields leave the server
```

### Templates

```html
{% extends "base.html" %}
{% block content %}
  <h1>{{ title }}</h1>
  <ul>
    {% for book in books %}<li>{{ book.title }} by {{ book.author.name }}</li>{% end %}
  </ul>
{% endblock %}
```

```python
return c.render("books.html", title="Books", books=books)
```

### WebSockets

```python
from hayabusa import upgradeWebSocket

@app.get("/ws/:room")
@upgradeWebSocket
def chat(c):
    room = c.req.param("room")
    return {"onOpen":    lambda event, ws: ws.subscribe(room),
            "onMessage": lambda event, ws: app.publish(room, event.data)}   # reaches every worker
```

### Sessions, CSRF and security headers

```python
from hayabusa import middleware as mw

app.use(mw.secure_headers())
app.use(mw.csrf())
app.use(mw.session(os.environ["SECRET_KEY"], secure=True))
```

## Start a project

```bash
pip install git+https://github.com/alecbush/hayabusa
pip install "git+https://github.com/alecbush/hayabusa#subdirectory=core"   # optional Rust core; needs Rust
hayabusa new mysite
cd mysite
hayabusa dev            # restarts on change, defaults to http://127.0.0.1:3000
```

```
mysite/
  app.py              routes and the server entry point
  models.py           ORM models
  templates/          base.html, index.html
  static/             served at /static
  Dockerfile
```

## Documentation

| | |
|---|---|
| [Getting started](docs/getting-started.md) | install, hello world, project layout |
| [Concurrency](docs/concurrency.md) | workers, inline handlers, `@threaded`, safety nets |
| [Routing](docs/routing.md) | routes, parameters, sub-apps, middleware, errors |
| [Requests and responses](docs/requests-and-responses.md) | the context, forms, uploads, cookies, streaming, static files and their caching, ranges and compression |
| [Schemas](docs/schemas.md) | typed validation of request data and responses |
| [Templates](docs/templates.md) | syntax, layouts, escaping |
| [Database and models](docs/db.md) | models, queries, relations, transactions, migrations |
| [Middleware](docs/middleware.md) | security headers, CSRF, sessions, CORS |
| [WebSockets](docs/websockets.md) | callbacks, publish/subscribe, authentication |
| [Testing](docs/testing.md) | in-process requests |
| [Deployment](docs/deployment.md) | configuration, Docker, systemd, proxies, platforms |
| [The Rust core](docs/rust-core.md) | the optional extension that makes the server faster |
| [Benchmarks](docs/benchmarks.md) | results and method |
| [API reference and AI agent skill](hayabusa/skill/SKILL.md) | every public name, checked against the code; `hayabusa skill` installs it in a project for coding agents |

## Examples

```bash
python examples/api/app.py            # REST API on the ORM (SQLite by default)
python examples/chat/app.py           # WebSocket chat rooms
```

## Limits

- HTTP/1.1 only. Put a reverse proxy (Caddy, nginx, a cloud load balancer) in front for TLS, HTTP/2 and compression.
- WebSocket publish/subscribe reaches the workers of one server. Bridge several servers through a broker.
- On Windows, `select()` limits each worker to about 500 connections.
- No admin interface, forms library or user system.
- Hayabusa is a server, not a WSGI/ASGI application, so it does not run on per-request function platforms.

## Repository layout

```
hayabusa/     the framework: server.py, db.py, schema.py, templates.py, middleware.py, cli.py
core/         the optional Rust core (hayabusa-core)
docs/         documentation
examples/     runnable apps
tests/        test suites, the HTTP parser fuzzer and the soak test
bench/        benchmarks (bench/python compares Python frameworks)
deploy/       Dockerfile and Compose file for the examples
```

## Development

```bash
pip install -e . -r requirements-dev.txt
bash tests/pg_setup.sh                # optional: the PostgreSQL the Postgres cases use
python tests/test_app.py && python tests/test_server.py && python tests/test_ws.py
python tests/test_db.py && python tests/test_schema.py
```

## License

[MIT](LICENSE)
