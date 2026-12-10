# Getting started

Hayabusa needs Python 3.10 or newer and nothing else. It runs on Linux, macOS and Windows.

## Install

```bash
pip install git+https://github.com/alecbush/fastsync
```

Optional extras: the [Rust core](rust-core.md) makes the server up to 1.8 times faster, and `orjson` makes `c.json()` faster. Both are used automatically when installed. PostgreSQL needs `psycopg[binary]`, MySQL needs `pymysql`, SQL Server needs `pyodbc`, and Oracle needs `oracledb`. SQLite needs nothing.

## Hello world

```python
# app.py
from hayabusa import Hayabusa

app = Hayabusa()


@app.get("/")
def index(c):
    return c.text("Hello, world")


@app.get("/users/:id{[0-9]+}")
def user(c):
    return c.json({"id": int(c.req.param("id"))})


if __name__ == "__main__":
    app.listen()
```

```bash
python app.py        # http://localhost:3000
```

That command is also the production server. There is no separate WSGI or ASGI server to install or configure. `app.listen()` starts one worker process per usable CPU and restarts any worker that crashes or hangs.

## Start a project

```bash
hayabusa new mysite
cd mysite
hayabusa dev         # one worker, debug on, restarts when a .py file changes
```

`hayabusa new` creates this layout:

```
mysite/
  app.py              routes, middleware, and the `app.listen()` entry point
  database.py         the database, and the folder of its migration files
  models.py           the ORM models, and db.bind() for them
  migrations/
    0001_initial.py   creates the notes table
  templates/
    base.html         the page frame, with {% block %} regions
    index.html        extends base.html
  static/
    style.css         served at /static/style.css
  Dockerfile
  requirements.txt
```

The layout is a convention, not a requirement. The only fixed names are `templates/`, which `c.render()` reads, and whatever folder you pass to `app.static()`. Both resolve relative to the file that creates the app, so the app works from any working directory.

The generated `database.py` opens the database and names its migrations folder:

```python
import os

from hayabusa.db import Database

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"),
              migrations=os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations"))
```

`models.py` defines the ORM models and binds them to that database:

```python
from hayabusa import orm

from database import db


class Note(orm.Model):
    text = orm.Text(max_length=500)
    created = orm.DateTime(auto_now_add=True)


db.bind([Note])
```

`migrations/0001_initial.py` creates their table. It is written as SQL for SQLite: for another database engine, delete it and run `hayabusa makemigrations`. When you change the models, `hayabusa makemigrations` writes the next file and `hayabusa migrate` applies it; see [Migrations](migrations.md). `database.py` names the folder next to itself, so the app finds it from any working directory.

The generated `app.py` is a complete small site: a page that lists notes from the database and a form that adds one.

```python
import os

from hayabusa import Hayabusa, HTTPException, migrations, threaded
from hayabusa import middleware as mw

from database import db
from models import Note

app = Hayabusa()
app.use(mw.secure_headers(hsts=False))   # set hsts=True once the site is HTTPS-only
app.use(mw.csrf())
app.static("/static", "static")


@app.get("/")
@threaded                                # talks to the database, so it runs on the thread pool
def index(c):
    return c.render("index.html", notes=Note.objects.order_by("-id")[:50])


@app.post("/notes")
@threaded
def add_note(c):
    text = (c.req.parseBody().get("text") or "").strip()
    if not 1 <= len(text) <= 500:
        raise HTTPException(422, "text must be 1-500 characters")
    Note.objects.create(text=text)
    return c.redirect("/", 303)


app.get("/healthz", lambda c: c.text("ok"))   # for load balancers and container health checks


if __name__ == "__main__":
    migrations.upgrade(db)               # applies the migrations/ files not yet applied
    app.listen()                         # PORT, HOST and WEB_CONCURRENCY environment variables apply
```

## The one rule: inline or `@threaded`

Hayabusa is synchronous. You never write `async` or `await`. Each worker process runs one event loop, and a handler runs in one of two places:

- **Inline (the default).** The handler runs on the event loop itself. This is the fastest path. While it runs, the worker serves nothing else, so an inline handler must not wait on anything.
- **`@threaded`.** The handler runs on the worker's thread pool. It may block on a database query, an HTTP call or `time.sleep()`, and the worker keeps serving other connections meanwhile.

Mark every handler that talks to a database or another service as `@threaded`. For an app where most handlers do, create it with `Hayabusa(threaded=True)` and every handler runs on the pool. [Concurrency](concurrency.md) explains the model and its safety nets.

## Where to go next

| To do this | Read |
|---|---|
| Define routes, parameters, sub-apps and middleware | [Routing](routing.md) |
| Read requests and build responses | [Requests and responses](requests-and-responses.md) |
| Render HTML | [Templates](templates.md) |
| Store data | [ORM](orm.md) |
| Change the database schema | [Migrations](migrations.md) |
| Add sessions, CSRF protection, CORS and security headers | [Middleware](middleware.md) |
| Push live updates | [WebSockets](websockets.md) |
| Test without a socket | [Testing](testing.md) |
| Go to production | [Deployment](deployment.md) |
