# Getting started

Hayabusa needs Python 3.10 or newer and nothing else. It runs on Linux, macOS and Windows.

## Install

```bash
pip install git+https://github.com/alecbush/hayabusa
```

Optional extras: the [Rust core](rust-core.md) makes the server up to 1.8 times faster, and `orjson` makes `c.json()` faster. Both are used automatically when installed. Supported databases are PostgreSQL (`pip install "hayabusa[postgres]"`), MySQL/MariaDB (`pip install "hayabusa[mysql]"`) and SQLite (built in).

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

Open `http://127.0.0.1:3000`. The development command sets `HOST=127.0.0.1` when `HOST` is missing or empty.
An explicit `HOST` or `app.listen(host=...)` can make the server reachable from other machines.
Keep it local because debug error pages include tracebacks. Running `python app.py` still defaults to `0.0.0.0`.

`hayabusa new` creates this layout:

```
mysite/
  app.py              routes, middleware, and the `app.listen()` entry point
  models.py           the database, the models, and db.bind() for them
  templates/
    base.html         the page frame, with {% block %} regions
    index.html        extends base.html
  static/
    style.css         served at /static/style.css
  Dockerfile
  .dockerignore       lists files for Docker builds. Add new application packages here.
  requirements.txt
```

The layout is a convention, not a requirement. The only fixed names are `templates/`, which `c.render()` reads, and whatever folder you pass to `app.static()`. Both resolve relative to the file that creates the app, so the app works from any working directory.

The generated `models.py` opens the database and binds the models to it:

```python
import os

from datetime import datetime

from hayabusa.db import Database, Model, col

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"))


class Note(Model):
    text: str = col(max_length=500)
    created: datetime = col(auto_now_add=True)


db.bind(Note)
```

The generated `app.py` is a complete small site: a page that lists notes from the database and a form that adds one.

```python
import os

from hayabusa import Hayabusa, HTTPException, threaded
from hayabusa import middleware as mw
from hayabusa.db import migrate

from models import Note, db

app = Hayabusa()
app.use(mw.secure_headers(hsts=False))
app.use(mw.csrf())
app.static("/static", "static")


@app.get("/")
@threaded
def index(c):
    return c.render("index.html", notes=Note.where().order(-Note.id).limit(50).all())


@app.post("/notes")
@threaded
def add_note(c):
    text = (c.req.parseBody().get("text") or "").strip()
    if not 1 <= len(text) <= 500:
        raise HTTPException(422, "text must be 1-500 characters")
    Note.create(text=text)
    return c.redirect("/", 303)


app.get("/healthz", lambda c: c.text("ok"))

if __name__ == "__main__":
    migrate(db.models)
    app.listen()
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
| Store data | [ORM](db.md) |
| Add sessions, CSRF protection, CORS and security headers | [Middleware](middleware.md) |
| Push live updates | [WebSockets](websockets.md) |
| Test without a socket | [Testing](testing.md) |
| Go to production | [Deployment](deployment.md) |
