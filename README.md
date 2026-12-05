<p align="center">
  <img src="assets/logo.svg" width="128" height="128" alt="Hayabusa logo: the head of a peregrine falcon">
</p>

<h1 align="center">Hayabusa</h1>

<p align="center"><strong>The fast synchronous Python web framework.</strong><br>
Hono-style routing, an ORM, templates, WebSockets and a production server, with no dependencies.</p>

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

- **Fast.** The fastest Python framework measured at rendering templates (45,500 requests/s against 28,900 for the next best) and, with `orjson` installed, at JSON. On plain text it is second only to socketify, which wraps a C++ server. It is 7 to 14 times faster than Django. See [Benchmarks](#benchmarks).
- **Synchronous.** No `async`, no `await`, no coloured functions. Handlers are plain functions and any blocking library works.
- **Complete.** Routing, middleware, templates, an ORM with migrations for five databases, sessions, CSRF protection, static files, WebSockets with publish/subscribe, and server-rendered components.
- **One process to deploy.** `python app.py` starts the pre-fork server. There is no gunicorn or uvicorn to install, configure and keep in step.
- **No dependencies.** Python 3.10+ on Linux, macOS or Windows. The PostgreSQL driver is built in.
- **Built to stay up.** Crashed and hung workers are replaced, slow clients time out, memory use is bounded, shutdown drains in-flight requests, and the HTTP parser is fuzzed against a reference implementation.

## Benchmarks

Requests per second, 2 worker processes each, measured with `wrk` on one machine (4-core VM, Python 3.13). Higher is better.

| Framework | Server | Plain text | JSON | HTML template |
|---|---|---:|---:|---:|
| **Hayabusa** | built in | **109,794** | **89,425** (108,770 with orjson) | **45,540** |
| socketify | built in (C++) | 138,956 | 97,526 | 28,910 |
| BlackSheep | uvicorn | 75,741 | 72,345 | 28,331 |
| aiohttp | gunicorn + uvloop | 70,293 | 58,554 | 27,289 |
| Starlette | uvicorn | 69,193 | 59,733 | 26,324 |
| Sanic | built in | 60,666 | 56,922 | 27,255 |
| Falcon | granian | 62,327 | 51,002 | 17,423 |
| Bottle | granian | 53,110 | 51,232 | 17,274 |
| Litestar | uvicorn | 39,518 | 37,462 | 20,098 |
| Robyn | built in (Rust) | 38,614 | 38,635 | 20,089 |
| FastAPI | uvicorn | 19,618 | 17,726 | 12,776 |
| Django | granian | 15,001 | 13,098 | 3,106 |
| Flask | granian | 13,517 | 12,858 | 9,575 |
| Tornado | built in | 11,821 | 12,418 | 9,958 |

These are inline handlers, the fast path. Handlers marked `@threaded` (the ones that wait on a database) measured 38,835 / 43,428 / 30,318.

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
