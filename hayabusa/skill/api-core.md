# hayabusa API reference: core framework

Part of the hayabusa agent skill (see SKILL.md). Generated from the source and checked by running every example.

## Overview

`hayabusa` is a synchronous HTTP/1.1 + WebSocket framework with no dependencies (Python >= 3.10). Handlers are plain functions `handler(c) -> response`. There is no `async`/`await`.

Public names in `hayabusa` (from `hayabusa/__init__.py`):

| Name | Kind | Section |
|---|---|---|
| `Hayabusa` | class | [Application](#application-hayabusa) |
| `Context` | class (the `c` passed to handlers; never construct it) | [Context](#context-c-and-responses) |
| `HTTPException` | exception | [Errors](#errors-httpexception-notfound-onerror) |
| `UploadFile` | class | [Request](#request-creq) |
| `WebSocket`, `WSEvent` | classes | [WebSockets](#websockets) |
| `upgradeWebSocket` | function / decorator | [WebSockets](#websockets) |
| `threaded` | decorator | [Concurrency](#concurrency-inline-vs-threaded) |
| `serve` | function | [Running the server](#running-the-server-listen-and-serve) |
| `__version__` | str (e.g. `"0.4.0"`) | |

Submodules load only when imported: `hayabusa.db`, `hayabusa.schema`, `hayabusa.templates`, `hayabusa.middleware` (documented in other sections). `from hayabusa import db` works.

Minimal app:

```python
from hayabusa import Hayabusa

app = Hayabusa()

@app.get("/")
def index(c):
    return c.text("Hello")

app.get("/ping", lambda c: c.text("pong"))   # non-decorator form

assert app.request("/")[2] == b"Hello"        # in-process test, no socket

if __name__ == "__main__":                     # required: workers are spawned on Windows
    app.listen(port=3000)                      # blocks until SIGTERM / Ctrl-C
```

## Application: `Hayabusa`

```
Hayabusa(root=None, threaded=False, debug=None)
```

| Parameter | Default | Meaning |
|---|---|---|
| `root` | directory of the file that called `Hayabusa()` (cwd if there is no file, e.g. a REPL) | Base for relative `static()` directories and the `templates/` directory. |
| `threaded` | `False` | `True`: every route handler runs on the worker thread pool, as if marked `@threaded`. Breaks WebSocket routes (see [Pitfalls](#pitfalls)). |
| `debug` | `os.environ.get("HAYABUSA_DEBUG") == "1"` | `True`: templates reload when changed; unhandled errors return the traceback in the 500 body. Never in production. |

Attributes and members:

| Member | Description |
|---|---|
| `app.root`, `app.threaded`, `app.debug` | Constructor values (plain attributes). |
| `app.templates` | `hayabusa.templates.Templates` for `<root>/templates`, created on first access (`reload=app.debug`). Assignable: `app.templates = Templates("views")`. Used by `c.render()`. |
| `app.max_body` | Class attribute, `10 * 1024 * 1024`. Largest request body in bytes; larger gets `413`. Set per app: `app.max_body = 50 * 1024 * 1024`. |
| `app.max_header` | `16 * 1024`. Largest request line + headers in bytes; larger gets `431`. |
| `app.max_headers` | `100`. Most header lines; more gets `431`. |
| `app.access_log` | Set by `listen(access_log=...)`; do not set directly. |
| `app.get/post/put/patch/delete/options/query/all/on` | Route registration. See [Routing](#routing). |
| `app.use` | Middleware. See [Middleware](#middleware). |
| `app.route(prefix, sub)` | Mount a sub-app. See [Sub-apps](#sub-apps-approute). |
| `app.static(...)` | Static files. See [Static files](#static-files-appstatic). |
| `app.notFound(fn)`, `app.onError(fn)` | Error handlers. See [Errors](#errors-httpexception-notfound-onerror). |
| `app.publish(topic, data)` | WebSocket pub/sub. See [WebSockets](#websockets). |
| `app.request(...)` | In-process test request. See [Testing](#testing-apprequest). |
| `app.listen(...)` | Run the server. See [Running the server](#running-the-server-listen-and-serve). |

## Routing

### Registration

```
app.get(path, handler=None)      app.post(path, handler=None)    app.put(path, handler=None)
app.patch(path, handler=None)    app.delete(path, handler=None)  app.options(path, handler=None)
app.query(path, handler=None)    # HTTP QUERY method (safe read with a body)
app.all(path, handler=None)      # GET POST PUT PATCH DELETE OPTIONS QUERY
app.on(methods, path, handler=None)   # methods: "PUT" or ["GET", "POST"]; any upper-case method name
```

- With `handler`: registers it and returns `handler`.
- Without `handler`: returns a decorator that registers the function and returns it unchanged.
- A handler takes one argument, the context `c`, and returns a response (see [Return values](#return-values)).
- `HEAD` requests are answered by the `GET` route; the body is dropped, headers (including `Content-Length`) are kept. `c.req.method` is `"HEAD"` inside the handler.
- No automatic `OPTIONS` or `405`: a method with no route goes to the not-found handler (`404`).
- Method names in requests must be upper-case letters (`head` gets `400`).

### Path syntax

| Pattern | Matches | Value |
|---|---|---|
| `/about` | exactly `/about` (trailing slash is significant: `/about/` is different) | |
| `/users/:id` | one non-empty segment (`[^/]+`) | `c.req.param("id")` |
| `/users/:id{[0-9]+}` | the regex inside `{}` (replaces `[^/]+`) | `c.req.param("id")` |
| `/posts/:year{[0-9]{4}}` | regex may contain one level of `{m,n}` quantifiers | |
| `/docs/:rest{.+}` | regex may span `/` | `c.req.param("rest")` |
| `/files/*` | `*` = `.*`, any characters including `/` and the empty string; not captured | read `c.req.path` |

Rules:

- Parameter names are `\w+`. Values are `str`, already percent-decoded.
- The whole pattern is anchored (`^...$`). The query string is not part of matching.
- The path is percent-decoded before matching, so `%2F` becomes `/` and `/name/a%2Fb` does not match `/name/:n`.
- Precedence: a path without `:` or `*` (static) is an exact lookup and always beats every pattern. Among patterns, the first registered wins. For duplicate registrations, the first wins.
- A pattern that repeats a parameter name (`/:a/:a`) raises `re.error` when routes are compiled (first request or server start).

```python
from hayabusa import Hayabusa

app = Hayabusa()

@app.get("/users/:id{[0-9]+}")
def user(c):
    return c.json({"id": int(c.req.param("id")), "all": c.req.param()})

@app.get("/posts/:year{[0-9]{4}}/:slug")
def post(c):
    return c.json(c.req.param())

app.get("/files/*", lambda c: c.text(c.req.path))
app.get("/users/me", lambda c: c.text("me"))            # static: beats /users/:id... patterns
app.on(["GET", "POST"], "/both", lambda c: c.text(c.req.method))
app.all("/any", lambda c: c.text(c.req.method))

assert app.request("/users/42")[2] == b'{"id":42,"all":{"id":"42"}}'
assert app.request("/users/abc")[0] == 404
assert app.request("/posts/2024/hello")[2] == b'{"year":"2024","slug":"hello"}'
assert app.request("/files/a/b.txt")[2] == b"/files/a/b.txt"
assert app.request("/files")[0] == 404                   # "/files/*" needs the slash
assert app.request("/both", method="PUT")[0] == 404      # no 405
assert app.request("/any", method="DELETE")[2] == b"DELETE"
assert app.request("/users/42", method="HEAD")[2] == b""
```

### Return values

A handler (and a middleware that answers itself) returns one of:

| Return | Response |
|---|---|
| `c.text(...)`, `c.json(...)`, `c.html(...)`, `c.body(...)`, `c.render(...)`, `c.stream(...)`, `c.redirect(...)`, `c.newResponse(...)` | as built |
| `str` | 200, `text/plain; charset=UTF-8` |
| `dict` or `list` | 200, `application/json` |
| `bytes` | 200, `application/octet-stream` |
| anything else, including `None` | `TypeError` -> `onError` -> 500 |

The builders return a tuple `(status, body, content_type)`; treat it as opaque.

## Middleware

```
app.use(mw)                 # every request
app.use(pattern, mw)        # requests whose path matches pattern
@app.use                    # decorator, every request
@app.use(pattern)           # decorator with pattern
```

Returns `mw`. A middleware is `mw(c, next)`:

- `next()` runs the rest of the chain (later middleware, then the handler) and returns its response.
- Return `next()`'s result, or return `None` after calling `next()` (the chain's response is used).
- Return a response without calling `next()` to answer directly (short-circuit). Return values are normalized like handler returns.
- Returning `None` without calling `next()` raises `RuntimeError("middleware returned nothing and did not call next()")` -> 500.
- `c.header()`/`c.cookie()` after `next()` still add headers to the response.
- If the handler raises, the exception propagates through the middleware (code after `next()` does not run unless you wrap `next()` in `try`). Headers added before the raise are kept on the error response. So set CORS/security headers before `next()`.
- `c.set(key, value)` / `c.get(key)` pass values to later middleware and the handler.
- Order: registration order (global and path-specific interleaved as registered).
- Middleware also runs for unmatched paths (the not-found handler is the end of the chain).
- With a `@threaded` handler, its middleware runs on the pool thread too.

Pattern matching (against the percent-decoded path):

| Pattern | Matches |
|---|---|
| omitted, `None`, `"*"` | every path |
| `"/api/*"` | `/api` and everything below `/api/` |
| `"/login"` | exactly `/login` |
| anything else (`"/users/:id"`, `"/a*"`) | only that literal string; parameters and other globs are NOT supported |

```python
import time
from hayabusa import Hayabusa, HTTPException

app = Hayabusa()

@app.use
def timing(c, next):
    start = time.perf_counter()
    res = next()
    c.header("Server-Timing", "app;dur=%.1f" % ((time.perf_counter() - start) * 1000))
    return res

@app.use("/api/*")
def auth(c, next):
    if c.req.header("authorization") != "Bearer secret":
        raise HTTPException(401, "unauthorized")
    c.set("user", "ann")
    return next()

@app.use("/maintenance")
def closed(c, next):
    return c.text("closed", 503)              # short-circuit: handler never runs

app.get("/api/me", lambda c: c.json({"user": c.get("user")}))
app.get("/maintenance", lambda c: c.text("never"))

s, h, b = app.request("/api/me", headers={"Authorization": "Bearer secret"})
assert (s, b) == (200, b'{"user":"ann"}') and "server-timing" in h
assert app.request("/api/me")[:3:2] == (401, b"unauthorized")
assert app.request("/maintenance")[0] == 503
```

Ready-made middleware (CORS, sessions, CSRF, security headers) is in `hayabusa.middleware`, documented separately.

## Sub-apps: `app.route`

```
app.route(prefix, sub) -> app
```

Copies `sub`'s routes and middleware into `app` under `prefix` (trailing `/` stripped). It is a one-time copy:

- Register the sub-app's routes and middleware before calling `route()`; later additions to `sub` are ignored.
- Sub route `"/"` becomes `prefix` itself (`/api`, not `/api/`); `"/users"` becomes `/api/users`.
- Sub middleware with no pattern or `"*"` becomes `prefix + "/*"`; a pattern `p` becomes `prefix + p`.
- NOT carried over: `sub.notFound`, `sub.onError`, `sub.threaded`, `sub.root`/`sub.templates`, `sub.max_body`. The parent app's settings apply (`c.app` is the parent). Mark sub-app handlers `@threaded` individually.
- Mounting can nest (mount `sub` into `mid`, then `mid` into `app`, in that order).

```python
from hayabusa import Hayabusa

api = Hayabusa()

@api.use
def tag(c, next):
    c.header("X-API", "1")
    return next()

api.get("/", lambda c: c.text("api root"))
api.get("/users", lambda c: c.json([]))

app = Hayabusa()
app.route("/api", api)
app.get("/", lambda c: c.text("home"))

assert app.request("/api")[2] == b"api root"
assert app.request("/api/users")[1]["x-api"] == "1"
assert "x-api" not in app.request("/")[1]
```

## Errors: `HTTPException`, `notFound`, `onError`

### `HTTPException`

```
HTTPException(status=500, message=None)
```

- Raise from a handler, middleware, a not-found handler, or an `upgradeWebSocket` factory to answer with `status`.
- Body: `message` (must be a `str`), or the standard reason phrase when `None` (`"Not Found"`, ...; `"Error"` for codes the server does not know, e.g. 418).
- Content type: class attribute `ctype`, default `b"text/plain; charset=UTF-8"` (bytes). Subclass to change it (`hayabusa.schema.ValidationError` answers JSON).
- Attributes: `status`, `message`, `ctype`.
- Not passed to `onError`. Headers set with `c.header()` before raising are sent.
- A non-`str` `message` (e.g. a dict) crashes response building: the connection gets a bare 500 and is closed. Use `c.json(..., status)` for JSON errors.

### `app.notFound(fn)`

`fn(c) -> response`, used when no route matches. Returns `fn` (usable as decorator). Default: `c.text("404 Not Found", 404)`. Middleware runs before it. Set the status yourself (`c.json(..., 404)` or `c.status(404)`), otherwise it is 200.

`c.notFound()` and `app.static()` misses raise `HTTPException(404)`: they answer plain `Not Found` and do NOT call the `notFound` handler.

### `app.onError(fn)`

`fn(err, c) -> response`, called for any exception other than `HTTPException` raised by a handler or middleware. Returns `fn`. `c.error` is also set to `err`. Default: logs the traceback on logger `"hayabusa"`, returns `500 Internal Server Error` (the traceback as body when `app.debug`). If `fn` itself raises (including `raise err` or an `HTTPException`), the failure is logged and the response is a plain `500 Internal Server Error`.

```python
from hayabusa import Hayabusa, HTTPException

app = Hayabusa()

@app.get("/taken")
def taken(c):
    raise HTTPException(409, "name taken")

app.get("/boom", lambda c: 1 / 0)
app.get("/gone", lambda c: c.notFound())

@app.notFound
def not_found(c):
    return c.json({"error": "no route", "path": c.req.path}, 404)

@app.onError
def on_error(err, c):
    if isinstance(err, ZeroDivisionError):
        return c.json({"error": "math"}, 500)
    raise err                                  # -> logged, plain 500

assert app.request("/taken")[::2] == (409, b"name taken")
assert app.request("/boom")[::2] == (500, b'{"error":"math"}')
assert app.request("/nope")[::2] == (404, b'{"error":"no route","path":"/nope"}')
assert app.request("/gone")[::2] == (404, b"Not Found")    # bypasses notFound
```

## Request: `c.req`

`c.req` is a `Req` (from `hayabusa.server`; never construct it).

| Member | Type / signature | Description |
|---|---|---|
| `method` | `str` | `"GET"`, `"POST"`, ... (`"HEAD"` for HEAD requests). |
| `path` | `str` | Percent-decoded path, no query string. |
| `raw_query` | `str` | Query string as sent, without `?` (`""` if none). Not decoded. |
| `body` | `bytes` | Raw body (`b""` if none). Whole body is in memory, max `app.max_body`. Chunked request bodies are decoded. |
| `param(name=None)` | `-> str \| None` / `dict` | Path parameter, or dict of all. |
| `query(name=None)` | `-> str \| None` / `dict` | First value of a query parameter (`+` and `%xx` decoded), or dict of first values. |
| `queries(name)` | `-> list[str]` | All values of a repeated query parameter (`[]` if absent). |
| `header(name=None)` | `-> str \| None` / `dict` | Header, case-insensitive. Repeated headers joined with `", "`. No argument: dict with lower-case names. Values decoded as latin-1. |
| `cookie(name=None)` | `-> str \| None` / `dict` | Cookie from the `Cookie` header; first occurrence wins; surrounding `"` stripped. |
| `text()` | `-> str` | Body decoded as UTF-8 (invalid bytes replaced). |
| `json()` | `-> Any` | `json.loads(body)`. Invalid or empty body raises `HTTPException(400, "invalid JSON body")`. Does not check `Content-Type`. |
| `parseBody(multi=False)` | `-> dict` | Form body. See below. Not cached: parses on every call. A repeated field keeps its last value; `multi=True` gives every field as a list of all its values. |

`parseBody()`:

- `application/x-www-form-urlencoded`: `dict[str, str]`. A repeated field keeps the last value.
- `multipart/form-data`: values are `str` for plain fields, `UploadFile` for file fields. A repeated field keeps the last value. Parts without a name are skipped.
- Any other `Content-Type`: raises `HTTPException(415, "expected a form body")`.
- Multipart without boundary or malformed: `HTTPException(400)`. More than 1000 parts, or more than 10,000 urlencoded fields: `HTTPException(413)`.

### `UploadFile`

`UploadFile(filename, content_type, data)` with attributes:

| Attribute | Type | Description |
|---|---|---|
| `filename` | `str` | Client file name reduced to its base name (`C:\x\a.png` -> `a.png`). Still untrusted: never use it as a disk path. |
| `content_type` | `str` | Part's `Content-Type` as sent by the client (default `text/plain`). |
| `data` | `bytes` | File contents. |

```python
import json
from hayabusa import Hayabusa, HTTPException, UploadFile

app = Hayabusa()

@app.get("/search")
def search(c):
    try:
        page = max(int(c.req.query("page") or 1), 1)
    except ValueError:
        raise HTTPException(400, "page must be a number")
    return c.json({"q": c.req.query("q"), "tags": c.req.queries("tag"), "page": page,
                   "ua": c.req.header("User-Agent"), "sid": c.req.cookie("sid")})

@app.post("/items")
def create(c):
    data = c.req.json()
    return c.json({"got": data}, 201)

@app.post("/upload")
def upload(c):
    form = c.req.parseBody()
    f = form.get("file")
    if not isinstance(f, UploadFile) or f.content_type != "image/png":
        raise HTTPException(422, "send a PNG in the 'file' field")
    return c.json({"name": form.get("name"), "filename": f.filename, "size": len(f.data)})

s, _, b = app.request("/search?q=a+b&tag=x&tag=y%20z&page=2",
                      headers={"User-Agent": "t", "Cookie": "sid=abc; theme=dark"})
assert json.loads(b) == {"q": "a b", "tags": ["x", "y z"], "page": 2, "ua": "t", "sid": "abc"}
assert app.request("/search?page=x")[0] == 400
assert app.request("/items", method="POST", body='{"a": 1}')[::2] == (201, b'{"got":{"a":1}}')
assert app.request("/items", method="POST", body="nope")[0] == 400

body = ('--B\r\nContent-Disposition: form-data; name="name"\r\n\r\nann\r\n'
        '--B\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n'
        'Content-Type: image/png\r\n\r\nPNGDATA\r\n--B--\r\n')
s, _, b = app.request("/upload", method="POST", body=body,
                      headers={"Content-Type": "multipart/form-data; boundary=B"})
assert json.loads(b) == {"name": "ann", "filename": "a.png", "size": 7}
```

## Context `c` and responses

Every handler and middleware receives `c` (a `Context`, one per request).

### Attributes and state

| Member | Description |
|---|---|
| `c.req` | The request (`Req`). |
| `c.app` | The `Hayabusa` app serving the request (the parent app for mounted sub-apps). |
| `c.error` | The exception passed to `onError`, else `None`. |
| `c.set(key, value)` | Store a per-request value. Returns `None`. |
| `c.get(key, default=None)` | Read it. |
| `c.var` | Read-only view: dict of all `set()` values (`{}` if none). |

### Response builders

All return the response; `return` it from the handler. `status=None` means "the value from `c.status()`, default 200". `headers` is a dict added via `c.header()`.

| Signature | Content-Type |
|---|---|
| `c.text(s, status=None, headers=None)` | `text/plain; charset=UTF-8` |
| `c.json(obj, status=None, headers=None)` | `application/json` |
| `c.html(s, status=None, headers=None)` | `text/html; charset=UTF-8` |
| `c.body(data, status=None, headers=None, content_type="application/octet-stream")` | `content_type`; `data` is `bytes` |
| `c.render(name, /, **values)` | `text/html; charset=UTF-8`; renders `name` from `app.templates`; status from `c.status()`; no `headers` argument |
| `c.stream(iterable, content_type="text/plain; charset=UTF-8", status=None, headers=None, length=None)` | see [Streaming](#streaming-and-server-sent-events) |
| `c.redirect(location, status=302)` | none; sets `Location`; ignores `c.status()`. Use 303 after a form POST. `location` is not validated (do not pass unchecked user input: open redirect). |
| `c.newResponse(body, status=None, headers=None)` | `application/octet-stream`, or none when `body` is empty/`None`; `body` is `str` or `bytes` |

`c.json` serialization: `json` stdlib with compact separators and `ensure_ascii=False`, or `orjson` if installed (`pip install hayabusa[fast]`). Extra types: objects with `to_dict()` (ORM models) -> its result; `datetime`/`date`/`time` -> ISO 8601; `Decimal`, `UUID` -> `str`; `bytes` -> base64 `str`. Other types raise `TypeError` (-> 500).

Responses with status 1xx, 204 or 304 are sent without a body and without `Content-Type`.

### Status, headers, cookies

| Signature | Description |
|---|---|
| `c.status(code)` | Default status for builders called later without `status`. Returns `None`. |
| `c.header(name, value)` | Append a response header (never replaces; calling twice sends two lines). `value` is `str()`-ed. Raises `ValueError` if `name` is not an HTTP token or `value` contains CR, LF or control characters. Value must be latin-1 encodable. Works in middleware after `next()`. Do not set `Content-Type` or `Content-Length` this way (duplicates are sent); use `c.body(content_type=...)`. |
| `c.cookie(name, value, max_age=None, path="/", domain=None, secure=False, http_only=True, same_site="Lax")` | Add a `Set-Cookie` header. `max_age` in seconds; `max_age=0` deletes. `same_site=None` omits the attribute. Raises `ValueError` if `value` is not cookie-safe ASCII (no space, `"`, `,`, `;`, `\`); encode first, or use `hayabusa.middleware` sessions. |
| `c.notFound()` | Raises `HTTPException(404)` (plain `Not Found`; does not call `app.notFound`). |

```python
from hayabusa import Hayabusa

app = Hayabusa()

@app.post("/login")
def login(c):
    c.cookie("sid", "abc123", max_age=3600, secure=True)
    return c.redirect("/", 303)

@app.get("/created")
def created(c):
    c.status(201)
    c.header("X-Request-Id", "42")
    return c.json({"ok": True}, headers={"Cache-Control": "no-store"})

app.get("/csv", lambda c: c.body(b"a,b\n1,2\n", content_type="text/csv; charset=UTF-8"))
app.get("/empty", lambda c: c.newResponse(b"", 204))
app.get("/page", lambda c: c.html("<h1>Hi</h1>"))

s, h, b = app.request("/login", method="POST")
assert s == 303 and h["location"] == "/"
assert h["set-cookie"] == "sid=abc123; Path=/; Max-Age=3600; Secure; HttpOnly; SameSite=Lax"
s, h, b = app.request("/created")
assert (s, h["x-request-id"], h["cache-control"], b) == (201, "42", "no-store", b'{"ok":true}')
assert app.request("/csv")[1]["content-type"] == "text/csv; charset=UTF-8"
assert app.request("/empty")[:3:2] == (204, b"")
```

## Streaming and server-sent events

```
c.stream(iterable, content_type="text/plain; charset=UTF-8", status=None, headers=None, length=None)
```

- `iterable` yields `str` (UTF-8 encoded) or `bytes` chunks. Empty chunks are skipped.
- `length=None`: `Transfer-Encoding: chunked` on HTTP/1.1; on HTTP/1.0 the connection closes after the body.
- `length=N`: sent with `Content-Length: N`; the iterable must yield exactly `N` bytes (or raise to drop the connection).
- Chunks are pulled on the worker thread pool, never on the event loop, so the generator may block (`time.sleep`, queues, DB). Code inside runs on a thread: use thread-safe resources.
- The status line and headers are sent before the first chunk. An exception inside the generator is logged and the connection is closed.
- When the client disconnects, the generator is closed (its `finally` runs) once its current `next()` returns.
- An idle stream is not timed out by `idle_timeout` while the client is connected (it is dropped only if the client has left).
- A generator holds one pool thread while it waits for its next piece: each open stream uses one of `threads`, which `@threaded` handlers share. For long waits use `c.push()`.

```python
c.push(content_type="text/event-stream", status=None, headers=None) -> Push
```

- Return the `Push` from the handler. `ch.send(str | bytes) -> bool` (False once closed) and `ch.close()` work from any thread; each piece is sent at once.
- `ch.on_close`: called once, with no arguments, when the response has ended or the client left. `ch.closed`: `bool`.
- Holds no thread while idle and is not timed out by `idle_timeout`. A client that stops reading is dropped after `ws_max_pending` bytes. State is per worker.
- `app.request()` returns what was sent before the handler returned, then ends the body.
- There is no dedicated SSE helper: stream `text/event-stream` yourself.

```python
import time
from hayabusa import Hayabusa

app = Hayabusa()

@app.get("/events")
def events(c):
    def gen():
        for i in range(3):
            yield "data: %d\n\n" % i
            time.sleep(0.01)               # fine: runs on a pool thread
    return c.stream(gen(), content_type="text/event-stream",
                    headers={"Cache-Control": "no-cache"})

@app.get("/download")
def download(c):
    return c.stream(iter([b"abc", b"de"]), content_type="application/octet-stream", length=5)

s, h, b = app.request("/events")
assert h["transfer-encoding"] == "chunked"
assert b.startswith(b"9\r\ndata: 0\n\n\r\n")    # app.request returns the chunked encoding as-is
s, h, b = app.request("/download")
assert (h["content-length"], b) == ("5", b"abcde")
```

## Static files: `app.static`

```
app.static(prefix, directory, max_age=3600, immutable=False, fallback=None) -> handler
```

| Parameter | Meaning |
|---|---|
| `prefix` | URL prefix, e.g. `"/static"` (trailing `/` stripped). `"/"` or `""` serves at the site root. |
| `directory` | Directory to serve; relative paths resolve against `app.root`. |
| `max_age` | `Cache-Control: public, max-age=<max_age>` seconds. |
| `immutable` | `True`: `Cache-Control: public, max-age=31536000, immutable` (for fingerprinted files), except `.html`/`.htm`, which get `no-cache`. |
| `fallback` | File (relative to `directory`) served for a missing path whose last segment contains no `.` (single-page-app client routes). Missing paths with a `.` still get 404. |

Registers `GET prefix` and `GET prefix/*` (HEAD works). Behaviour:

- `ETag`, `Last-Modified`, `Cache-Control`, `X-Content-Type-Options: nosniff`, `Accept-Ranges: bytes`. `If-None-Match` / `If-Modified-Since` -> 304.
- `Range` -> 206 (one range) or `multipart/byteranges` (up to 16 ranges); unsatisfiable -> 416; `If-Range` honoured.
- Precompressed siblings: if `file.br` or `file.gz` exists and is not older than `file`, it is sent with `Content-Encoding` to clients whose `Accept-Encoding` accepts it (`Vary: Accept-Encoding`).
- A directory serves its `index.html`; a directory URL without trailing slash gets 301 to the slash form. No directory listings.
- Dot-files / dot-directories, paths with `//`, file paths ending in `/`, paths escaping `directory` (`..`, symlinks out), and missing files -> `404 Not Found` via `HTTPException` (does not call `app.notFound`).
- Content type from an internal table of web types, then `mimetypes`; `text/*`, JS, JSON, XML get `; charset=UTF-8`.
- Files up to 4 MB are read on the event loop; larger ones are streamed from the thread pool.
- Root static (`prefix="/"`) registers the pattern `/*`; patterns are tried in registration order, so register it after your pattern routes or it shadows them (static paths like `/about` still win).

```python
import os, tempfile
from hayabusa import Hayabusa

root = tempfile.mkdtemp()
os.makedirs(os.path.join(root, "public", "docs"))
open(os.path.join(root, "public", "style.css"), "w").write("body{}")
open(os.path.join(root, "public", "docs", "index.html"), "w").write("<h1>docs</h1>")
open(os.path.join(root, "public", "index.html"), "w").write("<div id=app></div>")

app = Hayabusa(root=root)
app.static("/static", "public", max_age=60)
app.static("/app", "public", immutable=True, fallback="index.html")

s, h, b = app.request("/static/style.css")
assert (s, h["content-type"], h["cache-control"]) == (200, "text/css; charset=UTF-8", "public, max-age=60")
assert app.request("/static/style.css", headers={"If-None-Match": h["etag"]})[0] == 304
assert app.request("/static/style.css", headers={"Range": "bytes=0-3"})[::2] == (206, b"body")
assert app.request("/static/docs")[1]["location"] == "/static/docs/"
assert app.request("/static/docs/")[2] == b"<h1>docs</h1>"
assert app.request("/static/missing.css")[0] == 404
assert app.request("/app/settings/profile")[2] == b"<div id=app></div>"   # SPA fallback
assert app.request("/app/missing.js")[0] == 404
```

## Concurrency: inline vs `@threaded`

Each worker process runs one event loop (epoll / kqueue / select) plus a thread pool (`threads`, default 512, started on demand).

- **Inline (default)**: the handler runs on the event loop. Fastest, but while it runs the worker serves nobody else. If the loop does not turn for `worker_timeout` seconds (default 30), the master kills and replaces the worker (all its connections drop).
- **`@threaded`**: the handler and its middleware run on a pool thread; the loop keeps serving. Costs a thread hand-off (~30% fewer requests/s for trivial handlers).

```
threaded(fn) -> fn          # sets fn._threaded = True; decorator order relative to @app.get does not matter
Hayabusa(threaded=True)     # every route handler threaded
```

Must NEVER run inline (mark `@threaded`, or use `Hayabusa(threaded=True)`):

- database queries (`hayabusa.db` or any driver), HTTP calls to other services, file reads/writes (other than `app.static`), `time.sleep`, waiting on locks/queues/events, subprocesses, CPU work longer than a few milliseconds.
- The same applies to WebSocket callbacks (`onOpen`, `onMessage`, `onClose`), which always run on the loop: hand slow work to a thread and call `ws.send()` from it.

Safe inline: reading the request, computing, building responses, rendering templates from data in memory, reading module-level caches.

Thread rules:

- `@threaded` handlers in one worker run concurrently: protect shared mutable state with `threading.Lock`. The ORM gives each thread its own connection.
- Each worker is a separate process: module-level variables are per worker, not shared.
- Pool saturation: a `@threaded` request that waits longer than `request_timeout` (default 30 s) for a free thread gets `503 Service Unavailable` with `Retry-After: 5`.
- A threaded handler that never returns holds its thread forever (threads cannot be killed). Give outgoing calls timeouts.
- `c.stream()` generators always run on the pool, even from inline handlers.
- WebSocket routes must not be threaded: they answer `500 WebSocket routes cannot be @threaded`.
- `app.request()` runs threaded handlers in the calling thread.

```python
import threading, time
from hayabusa import Hayabusa, threaded

app = Hayabusa()
hits = 0
lock = threading.Lock()

@app.get("/slow")
@threaded                      # may block: runs on the worker's thread pool
def slow(c):
    global hits
    time.sleep(0.01)           # stands in for a DB query / HTTP call
    with lock:
        hits += 1
    return c.json({"hits": hits})

app.get("/fast", lambda c: c.text("inline"))         # never blocks: inline
app.get("/also", threaded(lambda c: c.text("ok")))   # non-decorator form

assert app.request("/slow")[2] == b'{"hits":1}'
```

## WebSockets

### `upgradeWebSocket`

```
upgradeWebSocket(factory=None, *, origins=None, protocols=None, max_message=1048576) -> handler
```

Use as `app.get(path, upgradeWebSocket(factory))`, `@upgradeWebSocket`, or `@upgradeWebSocket(origins="*")` under `@app.get(path)`. Register it on a `GET` route.

`factory(c)` runs during the upgrade request (after middleware, inline on the loop). It has the full request (`c.req.param`, `query`, `cookie`, `c.get(...)` from middleware). It returns a dict of callbacks (any subset, or `None` for none):

| Key | Called as | When |
|---|---|---|
| `"onOpen"` | `fn(evt, ws)` | after the 101 is sent; `evt` fields are empty |
| `"onMessage"` | `fn(evt, ws)` | each complete message; `evt.data` is `str` (text) or `bytes` (binary) |
| `"onClose"` | `fn(evt, ws)` | once, when the connection ends for any reason; `evt.code`, `evt.reason` (`1006` if the connection dropped without a close frame, `1005` if the close frame had no code) |

Raise `HTTPException` in `factory` to refuse (e.g. 401/403); the client never connects.

Upgrade checks (in order): method not GET -> 405; missing `Upgrade: websocket` / `Connection: upgrade` -> 426; `Sec-WebSocket-Version` != 13 -> 426; bad `Sec-WebSocket-Key` -> 400; origin not allowed -> 403.

| Option | Meaning |
|---|---|
| `origins=None` | A request with an `Origin` header must have the same host as its `Host` header (blocks cross-site WebSocket hijacking). Requests without `Origin` (non-browser) are allowed. |
| `origins=[...]` | Exact allowed `Origin` values, e.g. `["https://app.example.com"]`. |
| `origins="*"` | Any origin. Only for public endpoints that do not use cookies. |
| `protocols=["v1", ...]` | Subprotocols the server accepts; the first client-offered one in this list is selected (`ws.protocol`). No match: upgrade still succeeds without a subprotocol. |
| `max_message` | Largest message in bytes (after reassembly); larger closes with 1009. |

Headers set by middleware (`c.header`) are included in the 101 response.

Callback rules: callbacks run on the event loop (keep them fast; never block). An exception in `onOpen`/`onMessage` is logged and the socket is closed with 1011. An `"onError"` key is accepted but never called (`WSEvent.error` is always `None`).

### `WebSocket` (the `ws` argument)

| Member | Description |
|---|---|
| `ws.send(data) -> bool` | `str` -> text frame, bytes-like -> binary frame. `False` if not open. |
| `ws.close(code=1000, reason="")` | Start a close handshake (`reason` truncated to 123 bytes). If the client does not answer within 5 s the connection is dropped. |
| `ws.subscribe(topic)` | Join a topic (`str`). Removed automatically on close. |
| `ws.unsubscribe(topic)` | Leave a topic. |
| `ws.publish(topic, data)` | Send to every subscriber of `topic` in every worker, except this socket. |
| `ws.data` | `dict` for your per-connection state. |
| `ws.topics` | `set` of subscribed topics (read only). |
| `ws.readyState` | `1` open, `2` closing, `3` closed. |
| `ws.protocol` | Selected subprotocol or `None`. |
| `ws.max_message` | The route's `max_message`. |

`send`, `close`, `subscribe`, `unsubscribe`, `publish` may be called from any thread; calls from other threads are queued to the worker's loop and run in order.

### `WSEvent`

`WSEvent(data=None, code=None, reason="", error=None)`; attributes `data`, `code`, `reason`, `error`.

### Pub/sub: `app.publish`

```
app.publish(topic, data)
```

- Sends `data` (`str` -> text, `bytes` -> binary) to every socket subscribed to `topic` in every worker of this server (workers relay over private socket pairs; no broker). Includes the caller's own worker; excludes nobody (use `ws.publish` to exclude the sender).
- Thread-safe: call from callbacks, inline or `@threaded` handlers, or your own threads.
- Works only inside a running worker. Raises `RuntimeError("publish() works inside a running server")` in the master process, in `app.request()` tests, and before `listen()`. Threads started at import time run in the master (forked workers do not inherit them), so start background publishers lazily inside a worker (example below).
- With more than one worker, a message larger than 200 KB (topic + payload) raises `ValueError`. A worker that falls more than 64 MB behind in relayed messages has messages dropped (logged).
- Across several servers, use an external broker and call `app.publish()` when a message arrives.

### Server-managed behaviour

- Ping after `ws_ping` seconds (default 20) without incoming data; dropped if nothing arrives within another `ws_ping`.
- A client that does not read is dropped once `ws_max_pending` bytes (default 4 MB) are queued for it.
- On shutdown every socket gets close code 1001.
- Protocol errors close with the matching code: unmasked/reserved bits/bad frames 1002, invalid UTF-8 1007, too big 1009. Fragmented messages are reassembled. No compression extension.
- WebSockets cannot be exercised with `app.request()` (it returns the 101 status only); test with a real server.

```python
import json, os, threading, time
from hayabusa import Hayabusa, HTTPException, upgradeWebSocket

app = Hayabusa()

@app.get("/ws/:room{[a-z0-9-]{1,40}}")
@upgradeWebSocket
def chat(c):
    name = c.req.query("name")
    if not name:
        raise HTTPException(401, "name required")      # refuse the upgrade
    room = c.req.param("room")

    def on_open(evt, ws):
        ws.data["name"] = name
        ws.subscribe(room)
        ws.send(json.dumps({"type": "hello", "room": room}))

    def on_message(evt, ws):
        if isinstance(evt.data, str) and len(evt.data) <= 1000:
            ws.publish(room, json.dumps({"user": name, "text": evt.data}))  # others only
        if evt.data == "slow":
            threading.Thread(target=lambda: ws.send("done"), daemon=True).start()

    def on_close(evt, ws):
        app.publish(room, json.dumps({"type": "leave", "user": name, "code": evt.code}))

    return {"onOpen": on_open, "onMessage": on_message, "onClose": on_close}

# a background publisher, started lazily inside each worker process
_started, _lock = set(), threading.Lock()

def ticker():
    while True:
        time.sleep(5)
        app.publish("lobby", json.dumps({"type": "tick"}))

@app.use("/ws/*")
def start_ticker(c, next):
    with _lock:
        if os.getpid() not in _started:
            _started.add(os.getpid())
            threading.Thread(target=ticker, daemon=True).start()
    return next()

@app.post("/announce")
def announce(c):
    app.publish("lobby", c.req.text())                  # every worker
    return c.text("sent")

if __name__ == "__main__":
    app.listen(port=3000)
```

Browser client: `new WebSocket("ws://localhost:3000/ws/lobby?name=ann")`; reconnect with backoff on `onclose`.

## Running the server: `listen()` and `serve()`

```
app.listen(port=None, host=None, workers=None, **opts)
serve(app, port=3000, host="0.0.0.0", workers=None, backlog=2048, worker_timeout=30.0, **opts)
```

`app.listen` = `serve(app, port=int(port or $PORT or 3000), host=host or $HOST or "0.0.0.0", workers=workers, **opts)`. `port=0` means "use `$PORT`/3000", not an ephemeral port.

Both block in the calling (master) process until SIGTERM or SIGINT (also SIGBREAK on Windows), drain, and return `None`.

| Option | Default | Meaning |
|---|---|---|
| `port` | 3000 | TCP port. |
| `host` | `"0.0.0.0"` | Bind address; a value containing `:` uses IPv6 (e.g. `"::"`). Use `"127.0.0.1"` behind a local proxy. |
| `workers` | `$WEB_CONCURRENCY`, else usable CPUs | Worker processes. Usable CPUs = affinity mask, capped by the cgroup CPU quota (minimum 2 under a quota). `hayabusa.server.default_workers()` returns it. |
| `backlog` | 2048 | `listen()` backlog. |
| `worker_timeout` | 30.0 | Seconds a worker's loop may stall (blocking inline code) before the master SIGKILLs and replaces it. Stacks of all threads are printed to stderr shortly before (at `max(t-2, 0.8*t)` s). `0` disables. |
| `idle_timeout` | 15.0 | Close keep-alive connections idle this long. |
| `request_timeout` | 30.0 | A request must arrive completely within this (else 408). Also the longest a `@threaded` request waits for a pool thread (else 503). |
| `write_timeout` | 30.0 | Drop a client that has not accepted response bytes for this long. |
| `max_conn` | 10000 (500 on Windows) | Connections per worker; extra connections are accepted and closed at once. |
| `grace` | 10.0 | On shutdown, seconds in-flight requests and streams get to finish; workers still alive `grace + 2` s after the signal are killed. |
| `access_log` | `False` | `True`: one line per request to stdout, `METHOD target status bytes` (bytes = 0 for streams), flushed once a second. |
| `threads` | 512 | Max pool threads per worker (for `@threaded` and `c.stream`), started on demand; ~20 KB each when idle. If a thread cannot start, the worker logs it and keeps the threads it has. DB connections are capped separately (`max_connections`, 64 per server split across its workers). Lower (about 8) for many very short queries and no long waits. |
| `max_buffered` | 16 MiB | Per worker: request-body bytes held at once (over it, large uploads get 503) and unsent response bytes (over it, clients stalled > 1 s are dropped, largest first). Peak memory per worker is about 3 x this + 20 MB. |
| `ws_ping` | 20.0 | WebSocket keepalive interval/timeout (seconds). |
| `ws_max_pending` | 4 MiB | Max bytes queued to one WebSocket client before it is dropped. |

Process model and failure handling:

- Linux/macOS: workers are forked (`HAYABUSA_SPAWN=1` forces spawn). Linux uses one `SO_REUSEPORT` socket per worker. Windows: spawned workers re-import your module, find the app as a module-level variable (`RuntimeError("app must be a module-level variable to run on Windows")` otherwise), and share one socket.
- Port already in use: `OSError` from `listen()` before any worker starts.
- A crashed worker is restarted (after 1 s if it died within 1 s of starting). A worker slot failing to start 5 times in a row stops the server and `listen()` raises `RuntimeError("workers fail to start; see the log above")`. An unknown option (typo) causes exactly this: each worker dies with `TypeError: Hayabusa._loop() got an unexpected keyword argument ...`.
- If the master dies, workers notice within about a second and exit.
- Each worker on SIGTERM stops accepting, closes idle connections, sends 1001 to WebSockets, and finishes in-flight work within `grace`.
- HTTP limits: `app.max_body` (413), `app.max_header` / `app.max_headers` (431), HTTP/1.0 and 1.1 only (505), `Transfer-Encoding` other than `chunked` (501), conflicting `Content-Length`/`Transfer-Encoding` or missing/duplicate `Host` (400). `Expect: 100-continue` is answered. Keep-alive is the HTTP/1.1 default.
- HTTP only, no TLS: put nginx/Caddy/a load balancer in front (pass `Upgrade`/`Connection` headers for WebSockets).
- Logs go to logger `"hayabusa"` (stderr, INFO, format `time LEVEL [pid] message`).

```python
from hayabusa import Hayabusa, serve

app = Hayabusa()
app.get("/healthz", lambda c: c.text("ok"))

if __name__ == "__main__":
    app.listen(port=8080, host="127.0.0.1", workers=4, threads=16, access_log=True,
               idle_timeout=30, request_timeout=20, grace=5, worker_timeout=60)
    # equivalent: serve(app, port=8080, host="127.0.0.1", workers=4, ...)
```

## Environment variables

| Variable | Used by | Effect |
|---|---|---|
| `PORT` | `listen()` | Port when `port` is not given (default 3000). |
| `HOST` | `listen()` | Bind address when `host` is not given (default `0.0.0.0`). `hayabusa dev` sets a missing or empty `HOST` to `127.0.0.1`. |
| `WEB_CONCURRENCY` | `listen()`, `serve()` | Worker count when `workers` is not given. `hayabusa dev` defaults it to 1. |
| `HAYABUSA_DEBUG` | `Hayabusa()` | `1` sets `debug=True` when `debug` is not passed. Set by `hayabusa dev`. |
| `HAYABUSA_SPAWN` | `serve()` | `1` uses spawned workers (Windows mode) on Linux/macOS, for testing. |
| `HAYABUSA_SELECTOR` | workers | `select` forces `select()` (the Windows selector), for testing. |
| `HAYABUSA_CORE` | import | `0` disables the optional Rust fast path (`hayabusa_core`, separate package). |

Optional speedup: if `orjson` is importable, `c.json` uses it.

## Testing: `app.request()`

```
app.request(path, method="GET", headers=None, body=b"") -> (status: int, headers: dict, body: bytes)
```

Runs one request through the full stack (parser, routing, middleware, handler, error handlers) in-process; no socket, no server.

| Parameter | Meaning |
|---|---|
| `path` | Request target including query string, e.g. `"/users/7?x=1"`. Must start with `/` and be ASCII without spaces (percent-encode: `/a%20b`), else 400. |
| `method` | Upper-case method. |
| `headers` | Dict of request headers. `Host: test` is always sent: passing `Host` gives 400. `Content-Length` is added when `body` is non-empty: passing it too gives 400. |
| `body` | `bytes` or `str` (UTF-8 encoded). |

Return: status `int`; response headers as a dict with lower-case names (a repeated header keeps the last value, e.g. only the last `Set-Cookie`); body `bytes` (empty for HEAD).

Notes:

- `@threaded` handlers and stream generators run in the calling thread; results are complete on return.
- A `c.stream()` body without `length` comes back in raw chunked encoding (`b"5\r\nhello\r\n0\r\n\r\n"`).
- No cookie jar: pass `Cookie` headers yourself.
- `app.publish()` raises `RuntimeError` here; WebSocket routes return only the status (101 or the refusal), so connection behaviour needs a real server.
- Works with `unittest` and `pytest`.

```python
import json, unittest
from hayabusa import Hayabusa

app = Hayabusa()

@app.post("/login")
def login(c):
    form = c.req.parseBody()
    if form.get("password") != "pw":
        return c.text("bad login", 403)
    c.cookie("user", form["user"])
    return c.redirect("/me", 303)

app.get("/me", lambda c: c.json({"user": c.req.cookie("user")}))


class AppTests(unittest.TestCase):
    def test_login_flow(self):
        s, h, _ = app.request("/login", method="POST", body="user=ann&password=pw",
                              headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(s, 303)
        cookie = h["set-cookie"].split(";")[0]
        s, _, b = app.request("/me", headers={"Cookie": cookie})
        self.assertEqual(json.loads(b), {"user": "ann"})

    def test_bad_password(self):
        s, _, _ = app.request("/login", method="POST", body="user=ann&password=x",
                              headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(s, 403)


if __name__ == "__main__":
    unittest.main()
```

## CLI

Installed as the `hayabusa` console script; also `python -m hayabusa`. Invalid usage prints the usage text and exits with status 1.

| Command | Effect |
|---|---|
| `hayabusa new NAME` | Create project folder `NAME` (fails if it exists): `app.py`, `models.py`, `templates/base.html`, `templates/index.html`, `static/style.css`, `Dockerfile`, `requirements.txt`, `.gitignore`, `.dockerignore`, plus the agent skill (as `hayabusa skill NAME`). |
| `hayabusa skill [FOLDER]` | Copy the packaged agent skill files (`hayabusa/skill/*.md`) to `FOLDER/.claude/skills/hayabusa/` (default `.`), overwriting. |
| `hayabusa dev [SCRIPT]` | Run `python SCRIPT` (default `app.py`) with `HAYABUSA_DEBUG=1` and `WEB_CONCURRENCY=1` (unless already set). Polls every 0.5 s for changed `.py` files under the script's directory (skipping dot-dirs, `__pycache__`, `node_modules`, `venv`) and restarts the server (SIGTERM, then kill after 15 s). Templates are not watched (debug mode reloads them). `SCRIPT` must call `app.listen()` under `if __name__ == "__main__":`. |
| `hayabusa makemigrations [NAME]` | Write the next migration file in `migrations/` from changes in `models.py`. |
| `hayabusa makemigrations --empty NAME` | Write an empty migration for hand-written data changes. |
| `hayabusa migrate [up [REV]] [--sql]` | Apply unapplied migrations (up to `REV`). `--sql` prints SQL and runs nothing. |
| `hayabusa migrate down [REV] [--sql]` | Revert the last migration, or back to `REV` (`REV` stays applied; `base` reverts all). |
| `hayabusa migrate check` | Exit 1 if `models.py`, `migrations/` and the database disagree; prints `up to date` otherwise. |

The migration commands run in the project folder and need `models.py` defining `db = Database(url)` with `db.bind(...)` (see [api-db.md](api-db.md)). Production needs no CLI: run `python app.py`.

## Pitfalls

1. Always start the server under `if __name__ == "__main__":` and keep `app` a module-level variable. Spawned workers (Windows, `HAYABUSA_SPAWN=1`) re-import the module; without the guard each worker starts its own server.
2. Blocking work in an inline handler (DB query, HTTP call, `time.sleep`, file I/O, lock waits) stalls every connection on that worker, and after `worker_timeout` (30 s) the watchdog kills the worker. Mark such handlers `@threaded` or use `Hayabusa(threaded=True)`.
3. WebSocket callbacks always run on the event loop; the same no-blocking rule applies. Do slow work in a thread and `ws.send()` from it.
4. `Hayabusa(threaded=True)` makes WebSocket routes answer `500 WebSocket routes cannot be @threaded`. Keep `threaded=False` and mark HTTP handlers `@threaded` individually in apps with WebSockets (or set `handler._threaded = False` on the handler returned by `upgradeWebSocket`).
5. A mounted sub-app's `threaded=True`, `notFound`, `onError`, `root`, `templates` and `max_body` are ignored; only routes and middleware are copied, at `app.route()` time. Register sub-app routes before mounting.
6. Middleware patterns support only `*`, exact paths and `"/prefix/*"`. `app.use("/users/:id", mw)` raises `ValueError`; use `"/users/*"`.
7. A handler must return a response. Returning `None` (forgetting `return`) gives 500. Middleware must return `next()`'s result or call `next()`.
8. `c.header()` appends; it never replaces. Setting `Content-Type` via `c.header` sends two `Content-Type` headers. Use `c.body(data, content_type=...)`.
9. `HTTPException(status, message)`: `message` must be a `str`; a dict crashes the response. For JSON errors return `c.json(obj, status)`.
10. `c.notFound()` and static-file misses answer a plain `Not Found` and skip `app.notFound`. A `notFound` handler that forgets the status returns 200.
11. No 405 and no automatic OPTIONS: wrong method = 404. CORS preflight needs `hayabusa.middleware` CORS or an `app.options` route.
12. Trailing slashes are significant (`/users` != `/users/`); there is no redirect except for static directories.
13. `*` in a route is not captured; read `c.req.path`. Path values are percent-decoded before matching (`%2F` acts as `/`).
14. Static routes always beat patterns; patterns match in registration order. `app.static("/", ...)` registers `/*`, which shadows pattern routes registered after it: register it last.
15. `app.publish()` raises `RuntimeError` outside a running worker (in tests, at import time, in threads started before `listen()`). Start background publisher threads lazily inside the worker.
16. Module-level state is per worker process (and forked after import). Caches, counters and in-memory sessions are not shared between workers; use a database or external store. Do not open DB connections or start threads at import time expecting workers to share them.
17. Shared mutable state touched by `@threaded` handlers or stream generators needs a `threading.Lock`.
18. `c.req.json()` and `c.req.parseBody()` read the whole body (max `app.max_body`, 10 MB). `parseBody()` keeps only the last value of repeated fields and raises 415 for non-form content types; it re-parses on each call, so store the result.
19. `c.cookie()` values must be cookie-safe ASCII (no spaces, quotes, commas, semicolons); otherwise `ValueError` -> 500. Encode values (e.g. base64url) first.
20. `app.request()`: do not pass `Host` or `Content-Length` headers (400); the path must be percent-encoded ASCII; repeated response headers keep only the last value; streamed bodies come back chunk-encoded.
21. A typo in a `listen()` option does not raise at the call: workers crash in a loop and `listen()` raises `RuntimeError("workers fail to start; see the log above")` after 5 attempts.
22. `listen(port=0)` does not pick a free port; it falls back to `$PORT` or 3000.
23. With `orjson` installed, `c.json` rejects non-`str` dict keys (`{1: "a"}`) that stdlib `json` accepts; use string keys.
24. No TLS and no HTTP/2: terminate TLS in a proxy. Behind a proxy, `c.req.header("x-forwarded-for")` holds the client IP; the server does not interpret it.
25. `debug=True` / `HAYABUSA_DEBUG=1` exposes tracebacks to clients. Never in production.
