# Requests and responses

Every handler and middleware receives the context `c`. The request is at `c.req`, and the methods on `c` itself build the response.

## Reading the request

| Call | Returns |
|---|---|
| `c.req.method`, `c.req.path` | the method and the URL-decoded path |
| `c.req.param("id")` | a path parameter; `c.req.param()` returns all of them |
| `c.req.query("q")` | the first value of a query parameter, or `None`; `c.req.query()` returns a dict |
| `c.req.queries("tag")` | every value of a repeated query parameter, as a list |
| `c.req.header("User-Agent")` | a header, case-insensitive; `c.req.header()` returns a dict with lower-case names |
| `c.req.cookie("sid")` | a cookie; `c.req.cookie()` returns a dict |
| `c.req.json()` | the parsed JSON body; invalid JSON answers 400 |
| `c.req.parseBody()` | a form body as a dict (URL-encoded or multipart); a field sent more than once keeps its last value; more than 10,000 URL-encoded fields or 1,000 multipart parts answer 413 |
| `c.req.parseBody(multi=True)` | the same with every field as a list of all its values (checkboxes, multi-selects) |
| `c.req.text()` | the body as a string |
| `c.req.body` | the raw body bytes |

All values that come from the client are strings. Declare a [schema](schemas.md) to convert and validate them, or do it yourself:

```python
@app.get("/search")
def search(c):
    try:
        page = max(int(c.req.query("page") or 1), 1)
    except ValueError:
        raise HTTPException(400, "page must be a number")
    ...
```

### File uploads

In a multipart form, a file field arrives as an `UploadFile` with `filename`, `content_type` and `data` (bytes).

```python
@app.post("/avatar")
@threaded
def avatar(c):
    f = c.req.parseBody().get("file")
    if not hasattr(f, "data") or f.content_type not in ("image/png", "image/jpeg"):
        raise HTTPException(422, "send a PNG or JPEG in the 'file' field")
    ...
```

`filename` is reduced to its base name, but it is still chosen by the client. Do not use it as a path on disk.

A request body may be at most 10 MB by default; larger ones are answered with 413. Change the limit with `app.max_body = 50 * 1024 * 1024`. The whole body is held in memory, so send very large uploads straight to object storage instead.

## Building the response

| Call | Sends |
|---|---|
| `c.text("hi")` | `text/plain` |
| `c.json({"ok": True})` | `application/json` |
| `c.html("<p>hi</p>")` | `text/html` |
| `c.render("page.html", title="Home")` | a [template](templates.md) from the `templates/` folder |
| `c.body(data, content_type="image/png")` | bytes with the content type you name |
| `c.redirect("/login")` | a 302 redirect; pass 303 after a form post |
| `c.stream(generator)` | a body produced piece by piece |
| `c.push()` | a channel: send pieces from any thread as things happen |
| `c.newResponse(b"", 204)` | a bare response with any status |

`c.text`, `c.json`, `c.html` and `c.body` take an optional status and a dict of headers: `c.json({"error": "taken"}, 409, headers={"Retry-After": "5"})`.

`c.header(name, value)` adds a response header; it also works in middleware after `next()`. `c.status(code)` sets the status for a builder called later without one. A header value that contains a line break raises `ValueError`, so client input cannot inject headers.

### JSON

`c.json()` serializes what the ORM returns without help: model instances become their fields, `datetime`, `date` and `time` become ISO 8601 strings, `Decimal` and `UUID` become strings, and bytes become base64.

### Cookies

```python
c.cookie("theme", "dark", max_age=365 * 86400)
c.cookie("theme", "", max_age=0)          # delete it
```

Cookies are `HttpOnly` and `SameSite=Lax` by default. Pass `secure=True` on HTTPS sites. The value must be plain cookie-safe ASCII. For anything else, and for values the visitor must not be able to change, use [sessions](middleware.md#sessions).

### Streaming and server-sent events

Pass a generator to `c.stream()`. Each piece is sent as soon as it is produced. The generator runs on the worker's thread pool, so it may wait between pieces. While it waits it holds one pool thread: each open stream takes one of the worker's `threads` (512 by default), which `@threaded` handlers share. For long-lived connections that mostly wait, use `c.push()` below.

```python
@app.get("/events")
def events(c):
    def feed():
        try:
            while True:
                yield "data: %s\n\n" % json.dumps(next_event())    # may block
        finally:
            unsubscribe()          # runs when the client disconnects
    return c.stream(feed(), content_type="text/event-stream")
```

When the client goes away, the generator is closed, so its `finally` blocks run.

### Push: events sent as they happen

`c.push()` returns a channel to keep. Return it from the handler; then any thread may call `ch.send(data)`, and each piece goes out at once. `ch.close()` ends the response. Unlike a `c.stream()` generator, a channel holds no thread while it waits, so one worker keeps thousands open.

```python
listeners = set()                      # per worker: each worker has its own

@app.get("/events")
def events(c):
    ch = c.push()                      # content_type defaults to text/event-stream
    ch.send("retry: 2000\n\n")        # sent right after the response head
    listeners.add(ch)
    ch.on_close = lambda: listeners.discard(ch)   # the client left, or ch.close() was called
    return ch

def announce(text):                    # from any thread: a handler, a queue consumer, a timer
    for ch in list(listeners):
        ch.send("data: %s\n\n" % text)
```

`ch.send()` returns `False` once the channel is closed. A client that does not read is dropped once `ws_max_pending` bytes wait for it. To reach the listeners of every worker, run `announce` where each worker can see the event, for example from a WebSocket topic each worker subscribes to, or from a database or queue each worker polls.

If you know the total size up front, pass `length=` (`c.stream(gen(), length=size)`): the response then carries a `Content-Length` instead of chunked encoding, so clients can show progress. The generator must yield exactly that many bytes; raise to abort, and the connection is dropped.

## Static files

```python
app.static("/static", "static")           # <app folder>/static/app.css -> /static/app.css
app.static("/", "dist", immutable=True, fallback="index.html")   # a built single-page app
```

- **Caching.** Responses carry an `ETag`, `Last-Modified` and `Cache-Control: public, max-age=3600` (change it with `max_age=`). A matching `If-None-Match` (one tag, a list, a weak `W/` tag, or `*`), or an `If-Modified-Since` no older than the file, is answered with 304. When both are sent, `If-None-Match` decides.
- **Fingerprinted builds.** With `immutable=True`, meant for build output whose names change with their content (`app.3f9a1c.js`), files are sent with `Cache-Control: public, max-age=31536000, immutable` and HTML with `no-cache`, so a new deploy is picked up at once while assets are never fetched twice.
- **Single-page apps.** With `fallback="index.html"`, a missing path whose last segment has no dot, such as the client-side route `/settings/profile`, gets that file. A missing asset such as `/app.js` still gets 404.
- **Byte ranges.** A single range (`Range: bytes=0-99`, `bytes=500-`, `bytes=-500`) gets 206 with `Content-Range`; several (`bytes=0-99,500-599`) get a 206 `multipart/byteranges` body. Ranges past the end are dropped, and if none is left the answer is 416. Malformed headers, more than 16 ranges, or overlapping ranges that add up to more than the file get the whole file. `If-Range` accepts the ETag or the `Last-Modified` date. This lets browsers seek in audio and video and resume downloads.
- **Precompressed files.** If `app.css.br` or `app.css.gz` sits next to `app.css` and is no older than it, clients that accept brotli or gzip get those bytes with `Content-Encoding: br` or `gzip`. The client's `Accept-Encoding` q values choose between the two, and brotli wins a tie. Create them at build time, e.g. `brotli -k -q 11 static/*.css` and `gzip -k -9 static/*.css`. Every file with such a sibling is sent with `Vary: Accept-Encoding`.
- **Folders.** A folder serves its `index.html`: `/static/docs/` sends `static/docs/index.html`, and `/static/docs` is redirected (301) to `/static/docs/` so relative links in the page work. A folder without `index.html` gets 404; folders are never listed. A path with `//`, or a file path that ends in `/`, gets 404 too, so neither can slip past middleware.
- **Content types.** A built-in table covers web file types (`.js` is always `text/javascript`, `.wasm` `application/wasm`, `.woff2` `font/woff2`, ...), so the answer does not depend on the Python version or the Windows registry. Other extensions fall back to Python's `mimetypes`.
- **Speed.** Files up to 256 KB are read inline, since a hop to the thread pool costs more than reading a file the OS has cached; where each path resolves (and which `.br` / `.gz` siblings it has) is remembered for one second, so a new sibling can take a second to be noticed. File contents are always read fresh. Bigger bodies stream from the thread pool, still with an exact `Content-Length`, so a large file never holds up the worker's other connections. If a file shrinks while it is being sent, the connection is dropped rather than a short body sent. On slow or network disks, put the folder behind the proxy or a CDN instead.
- **Safety.** Dot-files and any path that leaves the folder, symlinks included, get 404.

This is meant for an app's own CSS, scripts and images. For large downloads or heavy static traffic, let the reverse proxy or a CDN serve the folder.
