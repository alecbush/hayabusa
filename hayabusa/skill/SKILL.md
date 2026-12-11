---
name: hayabusa
description: Build, change, test, debug or deploy a web app that uses the hayabusa Python framework (`from hayabusa import Hayabusa`, `hayabusa.db`, `hayabusa.schema`, `hayabusa.templates`, `hayabusa.middleware`, `app.listen()`). Use for routes, handlers, request/response handling, ORM models and queries, migrations, schemas, templates, middleware (sessions, CSRF, CORS), WebSockets, static files, workers, and "worker is not responding" hangs.
---

# hayabusa

Synchronous Python web framework, no dependencies, Python >= 3.10. Handlers are plain functions `def handler(c): return c.text(...)`. There is no `async`/`await` anywhere: never write `async def` handlers.

## Read the reference before writing code

The API is not Flask, FastAPI or Django; names differ. Look up every call you are not sure of in these files next to this one:

| File | Covers |
|---|---|
| `api-core.md` | `Hayabusa`, routing, middleware registration, sub-apps, errors, `c.req`, `c` responses, streaming/SSE, static files, `@threaded`, WebSockets and pub/sub, `listen()`/`serve()`, env vars, `app.request()` testing, CLI, pitfalls |
| `api-db.md` | `hayabusa.db`: `Database`, query builder, models, fields, relations, QuerySet, upsert, transactions, raw SQL, exceptions, migrations |
| `api-schema-templates-middleware.md` | `hayabusa.schema` validation, `hayabusa.templates` syntax and `c.render`, `hayabusa.middleware` (`session`, `csrf`, `cors`, `secure_headers`, `sign`/`unsign`) |

Search them with grep (e.g. `grep -n "def \|^### " api-core.md`) instead of guessing.

## Shape of an app

```python
from hayabusa import Hayabusa, HTTPException, threaded

app = Hayabusa()                       # Hayabusa(threaded=True) runs every HTTP handler on the thread pool


@app.get("/")
def index(c):
    return c.text("Hello")


@app.get("/users/:id{[0-9]+}")         # :name param, optional {regex}
def user(c):
    return c.json({"id": int(c.req.param("id"))})


@app.post("/items")
@threaded                              # blocking work (DB, HTTP, files, sleep) must not run inline
def create(c):
    data = c.req.json()                # 400 on invalid JSON
    if "name" not in data:
        raise HTTPException(422, "name is required")   # message must be a str
    return c.json(data, 201)


if __name__ == "__main__":             # required: Windows spawns workers that re-import this module
    app.listen(port=3000)              # production server; blocks
```

Response builders return a value the handler must `return`: `c.text`, `c.json`, `c.html`, `c.body(bytes, content_type=...)`, `c.render("page.html", **values)`, `c.redirect(url, 303)`, `c.stream(...)`. Request: `c.req.param()`, `c.req.query()`, `c.req.queries()`, `c.req.header()`, `c.req.cookie()`, `c.req.json()`, `c.req.parseBody()` (forms, uploads), `c.req.path`, `c.req.method`.

## Rules that prevent the common failures

1. **Never block inline.** Inline handlers and WebSocket callbacks run on the worker's event loop. A DB query, HTTP call, file read, lock wait or `time.sleep` there stalls every connection of that worker, and after 30 s the watchdog logs `worker N is not responding: killing it`. Put `@threaded` on such handlers, or use `Hayabusa(threaded=True)` (but not in apps with WebSocket routes: those then answer 500; mark handlers individually instead).
2. **Guard the entry point** with `if __name__ == "__main__":` and keep `app` at module level.
3. **State is per worker process.** Globals, caches and in-memory sessions are not shared between workers. Use the database or signed cookies (`hayabusa.middleware.session`).
4. **Always `return` the response.** Returning `None` gives 500. Middleware must call and return `next()`.
5. **Middleware patterns** are only `"*"`, exact paths and `"/prefix/*"`; `"/users/:id"` never matches.
6. **`c.header()` appends**, never replaces. Set the content type through the builder (`c.body(..., content_type=...)`).
7. **Routing:** no 405, no automatic OPTIONS, trailing slash matters, static routes beat patterns, patterns match in registration order. Register `app.static("/", ...)` last.
8. **ORM (`hayabusa.db`; there is no `hayabusa.orm`):** `from hayabusa.db import Database, Model, col, ref, many, fn, sql`, `db = Database(url)`, then `db.bind(Author, Book)` (varargs, not a list); create tables with `migrate(db.models)` in development or migration files (`hayabusa makemigrations`, `hayabusa migrate`) in production. Fields are annotations: `title: str = col(max_length=200)`, `published: date | None`, `author: Author = ref(backref="books")`, `tags: list[Tag] = many(backref="books")`. Queries start on the model class and take column objects: `Book.where(Book.price < 20, Book.author.name == "Ann").order(-Book.price).limit(10).all()`, `Book.get(1)`, `Book.create(...)`, `Book.upsert({...}, conflict=[Book.isbn])`. There is no `filter`, no `price__lt`, no `Q`/`F`, no `Model.objects`, no slicing; `if query:` raises (use `.exists()`). `book.author` raises `NotLoaded` unless the query had `.include(Book.author)` or `.lazy()`. `update()`/`delete()` without a condition raise unless `.all_rows()`. Tables by name: `db.table("books b").join("authors a", on="a.id = b.author_id").where(...).select(...).all()` (dicts). Native SQL: `db.sql("... :name", name=v).all()/.first()/.one()/.scalar()/.run()`. Errors: `DbError` root, `NotFound`, `MultipleFound`, `Conflict`, `Unavailable`, `NotLoaded`, `ValidationError`. Transactions: `with db.transaction():`. There is no `class Meta`, no `atomic`, no field `choices`. Every DB call belongs in a `@threaded` handler.
9. **Templates** live in `<app folder>/templates`; `{{ x }}` escapes, `{{! x }}` is raw, control blocks close with `{% end %}` (`{% block %}` closes with `{% endblock %}`; check `api-schema-templates-middleware.md` for the exact tags), no `{# #}` comments, an empty block body is an error. Nothing is injected: pass every value to `c.render` explicitly.
10. **Never enable `debug=True` / `HAYABUSA_DEBUG=1` in production**: it sends tracebacks to clients.

## Test without a server

`app.request(path, method="GET", body=None, headers=None)` runs the full stack in-process and returns `(status, headers, body_bytes)`:

```python
status, headers, body = app.request("/users/7")
assert status == 200 and body == b'{"id":7}'
```

Do not pass `Host` or `Content-Length` headers to it. Use it in unit tests and to check every change you make.

## Commands

`hayabusa new mysite` (project scaffold), `hayabusa dev [app.py]` (one worker, debug, auto-restart), `hayabusa makemigrations [name]`, `hayabusa migrate [up|down] [rev] [--sql]`, `hayabusa migrate check`, `hayabusa skill [folder]` (install this skill). Production: `python app.py`.

## Debugging a hang

`worker N is not responding` means an inline handler blocked for 30 s. Since 0.2.0 the worker prints every thread's stack to stderr just before it is killed: the frame at the top of the handler's thread is the blocking line. Move that work behind `@threaded`. Tune with `app.listen(worker_timeout=...)` (0 disables the watchdog).
