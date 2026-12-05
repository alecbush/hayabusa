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

- **Fast.** With its optional [Rust core](docs/rust-core.md), the fastest of the 14 Python frameworks measured on plain text, JSON and templates: 219,000 requests/s on plain text against 166,000 for the next best. In pure Python it is still first on templates and second on plain text. See [Benchmarks](#benchmarks).
- **Synchronous.** No `async`, no `await`, no coloured functions. Handlers are plain functions and any blocking library works.
- **Complete.** Routing, middleware, templates, an ORM with migrations for five databases, sessions, CSRF protection, static files, WebSockets with publish/subscribe, and server-rendered components.
- **One process to deploy.** `python app.py` starts the pre-fork server. There is no gunicorn or uvicorn to install, configure and keep in step.
- **No dependencies.** Python 3.10+ on Linux, macOS or Windows. The PostgreSQL driver is built in. The Rust core is an extra you can add; nothing needs it.
- **Built to stay up.** Crashed and hung workers are replaced, slow clients time out, memory use is bounded, shutdown drains in-flight requests, and the HTTP parser is fuzzed against a reference implementation.

## Benchmarks

Requests per second, 2 worker processes each, measured with `wrk` on one machine (4-core VM, Python 3.13). Higher is better.

| Framework | Server | Plain text | JSON | HTML template |
|---|---|---:|---:|---:|
| **Hayabusa + Rust core** | built in | **219,178** | **163,823** | **61,845** |
| **Hayabusa** (pure Python) | built in | **136,101** | **102,584** | **51,868** |
| socketify | built in (C++) | 165,933 | 111,722 | 35,081 |
| BlackSheep | uvicorn | 100,882 | 84,893 | 36,850 |
| Falcon | granian | 81,079 | 92,566 | 41,910 |
| Bottle | granian | 91,426 | 79,918 | 28,093 |
| Starlette | uvicorn | 86,387 | 72,808 | 33,464 |
| aiohttp | gunicorn + uvloop | 80,594 | 71,413 | 33,250 |
| Sanic | built in | 73,920 | 68,896 | 30,910 |
| Litestar | uvicorn | 46,864 | 46,870 | 25,174 |
| Robyn | built in (Rust) | 45,428 | 46,234 | 24,153 |
| Django | granian | 28,235 | 25,492 | 5,229 |
| FastAPI | uvicorn | 24,076 | 23,193 | 17,335 |
| Flask | granian | 17,478 | 16,746 | 12,588 |
| Tornado | built in | 15,315 | 14,656 | 11,591 |

These are inline handlers, the fast path. Handlers marked `@threaded` (the ones that wait on a database) measured 58,940 / 55,100 / 42,051. With `orjson` installed, JSON rises to 199,259 with the Rust core and 124,077 without.

Each framework is shown on the server where it did best; the full table, the method and the caveats are in [docs/benchmarks.md](docs/benchmarks.md). Reproduce with `python bench/python/run.py`.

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
