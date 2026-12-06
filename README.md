<p align="center">
  <img src="assets/logo.svg" width="128" height="128" alt="Hayabusa logo: the head of a peregrine falcon">
</p>

<h1 align="center">Hayabusa</h1>

<p align="center"><strong>The fast synchronous Python web framework.</strong><br>
Hono-style routing, an ORM, templates, WebSockets and a production server.<br>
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

- **Fast.** With its optional [Rust core](docs/rust-core.md), the fastest of the 14 Python frameworks measured on plain text, JSON and templates: 221,000 requests/s on plain text against 175,000 for the next best. In pure Python it is still first on templates and second on plain text. It also leads the PostgreSQL benchmark and the WebSocket echo benchmark. See [Benchmarks](#benchmarks).
- **Synchronous.** No `async`, no `await`, no coloured functions. Handlers are plain functions and any blocking library works.
- **Complete.** Routing, middleware, templates, an ORM with migrations for five databases, sessions, CSRF protection, static files, WebSockets with publish/subscribe, and server-rendered components.
- **One process to deploy.** `python app.py` starts the pre-fork server. There is no gunicorn or uvicorn to install, configure and keep in step.
- **No dependencies.** Python 3.10+ on Linux, macOS or Windows. The PostgreSQL driver is built in. The Rust core is an extra you can add; nothing needs it.
- **Built to stay up.** Crashed and hung workers are replaced, slow clients time out, memory use is bounded, shutdown drains in-flight requests, and the HTTP parser is fuzzed against a reference implementation.

## Benchmarks

All numbers are from one 4-core VM with Python 3.13: 2 worker processes per server on two CPUs, the load generator on the other two. Higher is better. Each framework is shown on the server where it did best. The full tables, the method and the caveats are in [docs/benchmarks.md](docs/benchmarks.md).

### HTTP

Requests per second, measured with `wrk`.

| Framework | Server | Plain text | JSON | HTML template |
|---|---|---:|---:|---:|
| **Hayabusa + Rust core** | built in | **220,639** | **166,460** | **56,545** |
| **Hayabusa** (pure Python) | built in | **119,540** | **104,784** | **48,722** |
| socketify | built in (C++) | 174,677 | 118,244 | 36,274 |
| BlackSheep | uvicorn | 97,267 | 78,050 | 33,709 |
| Falcon | granian | 90,396 | 81,680 | 37,544 |
| Starlette | uvicorn | 87,022 | 71,317 | 32,352 |
| aiohttp | gunicorn + uvloop | 85,501 | 76,124 | 33,474 |
| Bottle | granian | 85,453 | 92,998 | 36,345 |
| Sanic | built in | 79,201 | 70,647 | 32,369 |
| Litestar | uvicorn | 47,236 | 47,210 | 25,907 |
| Robyn | built in (Rust) | 46,693 | 45,008 | 24,298 |
| Django | granian | 29,714 | 17,937 | 4,444 |
| Flask | granian | 27,980 | 15,808 | 11,742 |
| FastAPI | uvicorn | 24,398 | 22,930 | 16,507 |
| Tornado | built in | 15,659 | 14,823 | 12,109 |

These are inline handlers, the fast path. Handlers marked `@threaded` (the ones that wait on a database) measured 85,380 / 85,923 / 53,624. With `orjson` installed, JSON rises to 200,891 with the Rust core and 118,133 without.

### PostgreSQL

Requests per second for routes that run one query each: read one row, read 20 rows, update one row.

| Stack | Server | One row | 20 rows | Update |
|---|---|---:|---:|---:|
| **Hayabusa**, built-in driver, no ORM | built in | **32,628** | **22,424** | **29,565** |
| **Hayabusa ORM** | built in | **22,712** | **13,772** | **23,889** |
| BlackSheep + asyncpg | uvicorn | 21,303 | 17,093 | 21,971 |
| Starlette + asyncpg | uvicorn | 20,275 | 15,482 | 16,891 |
| Falcon + psycopg | granian | 19,275 | 16,709 | 22,384 |
| Sanic + asyncpg | built in | 19,198 | 16,359 | 19,032 |
| aiohttp + asyncpg | gunicorn + uvloop | 18,911 | 14,010 | 19,673 |
| FastAPI + asyncpg | uvicorn | 10,486 | 7,291 | 10,618 |
| Django ORM | granian | 5,019 | 3,380 | 5,874 |
| FastAPI + SQLAlchemy async ORM | uvicorn | 3,118 | 2,230 | 2,463 |
| Flask + SQLAlchemy ORM | granian | 2,910 | 2,328 | 2,643 |

Hayabusa ran 8 pool threads per worker here; with the default 64 its ORM measured 19,976 / 13,412 / 18,176. The Rust core adds about 5% to these routes.

### WebSockets

Messages per second with 64 connections. Echo: each connection sends a message and waits for it to come back. Room: a message goes to all 16 members of a room.

| Framework | Server | Echo, 2 workers | Room of 16, 1 worker |
|---|---|---:|---:|
| **Hayabusa** | built in | **262,385** | **1,408,635** |
| aiohttp | gunicorn + uvloop | 216,818 | 844,934 |
| socketify | built in (C++) | 148,965 | 1,494,028 |
| BlackSheep | uvicorn | 140,880 | 380,218 |
| FastAPI | uvicorn | 132,337 | 348,880 |
| Starlette | uvicorn | 107,041 | 374,420 |
| Litestar | uvicorn | 88,078 | 363,750 |
| Sanic | built in | 65,520 | 202,944 |
| Tornado | built in | 47,311 | 29,044 |
| Django Channels | uvicorn | 14,432 | 9,318 |

With the room spread over 2 workers Hayabusa delivered 2,022,428 messages per second. The other frameworks keep rooms in one process and need a broker to do that. Tornado delivered its room messages unevenly: some took over 2 seconds.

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
    return c.json(Order.objects.get(id=int(c.req.param("id"))))
```

### ORM

```python
from hayabusa import orm

orm.connect("postgresql://app:secret@db/app")        # or sqlite:///app.db, mysql://, mssql://, oracle://

class Author(orm.Model):
    name = orm.Text(max_length=100)

class Book(orm.Model):
    title = orm.Text(max_length=200, index=True)
    price = orm.Decimal(10, 2)
    author = orm.ForeignKey(Author, related_name="books")

orm.migrate([Author, Book])

Book.objects.filter(price__lt=20, author__name__icontains="ann").select_related("author").order_by("-price")[:10]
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
pip install git+https://github.com/alecbush/fastsync
pip install "git+https://github.com/alecbush/fastsync#subdirectory=core"   # optional Rust core; needs Rust
hayabusa new mysite
cd mysite
hayabusa dev            # restarts on change; http://localhost:3000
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
| [Requests and responses](docs/requests-and-responses.md) | the context, forms, uploads, cookies, streaming, static files |
| [Templates](docs/templates.md) | syntax, layouts, escaping |
| [ORM](docs/orm.md) | models, queries, relations, transactions, migrations |
| [Middleware](docs/middleware.md) | security headers, CSRF, sessions, CORS |
| [WebSockets](docs/websockets.md) | callbacks, publish/subscribe, authentication |
| [Views](docs/views.md) | components rendered on the server and run in the browser |
| [Testing](docs/testing.md) | in-process requests |
| [Deployment](docs/deployment.md) | configuration, Docker, systemd, proxies, platforms |
| [The Rust core](docs/rust-core.md) | the optional extension that makes the server faster |
| [Benchmarks](docs/benchmarks.md) | results and method |
| [Coming from Django](docs/from-django.md) | how the pieces map |

## Examples

```bash
python examples/api/app.py            # REST API on the ORM (SQLite by default)
python examples/chat/app.py           # WebSocket chat rooms
python examples/ssr/demo_server.py    # server-rendered components that hydrate in the browser
```

## Limits

- HTTP/1.1 only. Put a reverse proxy (Caddy, nginx, a cloud load balancer) in front for TLS, HTTP/2 and compression.
- WebSocket publish/subscribe reaches the workers of one server. Bridge several servers through a broker.
- On Windows, `select()` limits each worker to about 500 connections.
- No admin interface, forms library or user system. See [Coming from Django](docs/from-django.md).
- Hayabusa is a server, not a WSGI/ASGI application, so it does not run on per-request function platforms.

## Repository layout

```
hayabusa/     the framework: server.py, orm.py, pg.py, templates.py, middleware.py, view.py, cli.py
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
python tests/test_orm.py && python tests/test_view.py
```

## License

[MIT](LICENSE)
