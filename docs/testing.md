# Testing

`app.request()` runs one request through the whole application (routing, middleware, handlers, error handling) inside the test process. No socket is opened and no server is started, so tests are fast and need no free port.

```python
status, headers, body = app.request("/users/7")
```

It returns the status as an `int`, the response headers as a dict with lower-case names, and the body as `bytes`.

```python
import json
import unittest

from app import app


class ApiTests(unittest.TestCase):
    def test_create_and_read(self):
        status, headers, body = app.request(
            "/notes", method="POST",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"text": "hello"}))
        self.assertEqual(status, 201)

        status, _, body = app.request("/notes?limit=1")
        self.assertEqual(json.loads(body)[0]["text"], "hello")

    def test_requires_login(self):
        self.assertEqual(app.request("/admin")[0], 403)

    def test_session_cookie(self):
        _, headers, _ = app.request("/login", method="POST", body="user=ann&password=pw",
                                    headers={"Content-Type": "application/x-www-form-urlencoded"})
        cookie = headers["set-cookie"].split(";")[0]
        self.assertEqual(app.request("/me", headers={"Cookie": cookie})[0], 200)
```

The same code works under `pytest`.

Things to know:

- The request is sent with `Host: test`.
- `@threaded` handlers and stream generators run in the calling thread, so the result is ready when `request()` returns. A streamed body comes back in its chunked encoding.
- If a response sets the same header twice (two cookies, for example), the dict holds the last one.
- WebSocket routes need a real server. Start one in a subprocess, as `tests/test_ws.py` does.

## A test database

Point the app at a throwaway database before importing it:

```python
import os, tempfile
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "test.db")

from app import app               # noqa: E402
from database import db           # noqa: E402
from hayabusa import migrations   # noqa: E402

migrations.upgrade(db)
```

Migration files hold SQL for one database engine, so the test database must run the same engine as production.

## The framework's own tests

```bash
pip install -e . -r requirements-dev.txt
python tests/test_app.py        # templates, static files, middleware, @threaded, watchdog, scaffold
python tests/test_server.py     # HTTP server and routing    (some cases need Postgres on 127.0.0.1:5433)
python tests/test_ws.py         # WebSockets
python tests/test_orm.py        # ORM on SQLite              (the Postgres half needs 127.0.0.1:5433)
python tests/test_migrations.py # migrations without the ORM, and the migrate commands
python tests/test_schema.py     # schemas: validation of input and output
python tests/fuzz_parser.py 60  # HTTP parser against h11 for 60 seconds
python tests/soak.py 120        # mixed hostile traffic for 2 minutes (needs Postgres)
```
