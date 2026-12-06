# Routing

A handler takes one argument, the context `c`, and returns a response.

## Routes

Register a handler with a decorator or by passing it directly:

```python
@app.get("/posts")
def list_posts(c):
    return c.json([])

app.post("/posts", create_post)
app.get("/ping", lambda c: c.text("pong"))
```

The methods are `app.get`, `app.post`, `app.put`, `app.patch`, `app.delete`, `app.options` and `app.query`. `QUERY` is a safe, read-only method that carries its criteria in the request body, for searches too big for a URL. `app.all(path, handler)` matches every method, and `app.on(["GET", "POST"], path, handler)` matches the ones you list. A `HEAD` request is answered by the matching `GET` route without a body.

When more than one route matches a request, a route with a fixed path wins over a pattern, and among patterns the one registered first wins.

## Path parameters

| Pattern | Matches | Read with |
|---|---|---|
| `/users/:id` | one path segment | `c.req.param("id")` |
| `/users/:id{[0-9]+}` | one segment that fits the regular expression | `c.req.param("id")` |
| `/files/*` | anything below `/files/` | `c.req.path` |

```python
@app.get("/posts/:year{[0-9]{4}}/:slug")
def post(c):
    year, slug = int(c.req.param("year")), c.req.param("slug")
    ...
```

`c.req.param()` with no argument returns all parameters as a dict. Parameter values are always strings and are already URL-decoded.

## Sub-apps

Build each part of a site as its own app and mount it under a prefix. Register the sub-app's routes before you mount it.

```python
api = Hayabusa()
api.get("/users", list_users)        # served at /api/users

app.route("/api", api)
```

Middleware registered on the sub-app applies only below its prefix.

## Middleware

A middleware takes `(c, next)`. Call `next()` to run the rest of the chain and get its response. Return without calling `next()` to answer the request yourself.

```python
@app.use                              # every request
def timing(c, next):
    start = time.perf_counter()
    res = next()
    c.header("Server-Timing", "app;dur=%.1f" % ((time.perf_counter() - start) * 1000))
    return res


@app.use("/admin/*")                  # only below /admin
def admins_only(c, next):
    if not c.get("session").get("admin"):
        raise HTTPException(403)
    return next()
```

Middleware runs in the order you register it. `c.set(key, value)` passes a value to later middleware and to the handler, which reads it with `c.get(key)`.

Headers that must appear on error responses too, such as security or CORS headers, should be set before `next()`: a handler that raises skips the code after it.

The built-in middleware is described in [Middleware](middleware.md).

## Errors

Raise `HTTPException` anywhere to stop and answer with a status:

```python
from hayabusa import HTTPException

raise HTTPException(404, "no such post")
```

Any other exception is logged with its traceback and answered with a plain `500 Internal Server Error`. Replace both defaults when you want your own pages:

```python
@app.notFound
def not_found(c):
    c.status(404)
    return c.render("404.html")


@app.onError
def on_error(err, c):
    if isinstance(err, orm.DoesNotExist):
        return c.json({"error": "not found"}, 404)
    raise err                         # anything else: the default 500
```

## Return values

A handler normally returns one of the `c.*` response builders. As a shortcut it may return a `str` (sent as plain text), a `dict` or `list` (sent as JSON), or `bytes`.
