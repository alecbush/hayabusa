"""hayabusa.server: the HTTP/1.1 + WebSocket server and the application class.

    from hayabusa import Hayabusa, HTTPException, threaded

    app = Hayabusa()

    @app.get("/")
    def index(c):
        return c.text("Hello")

    @app.get("/users/:id{[0-9]+}")
    @threaded                                   # may block: runs on the worker's thread pool
    def user(c):
        return c.json(User.get(id=int(c.req.param("id"))))

    @app.use("/api/*")
    def auth(c, next):
        if c.req.header("authorization") != "Bearer secret":
            raise HTTPException(401, "unauthorized")
        return next()

    if __name__ == "__main__":
        app.listen(port=3000)

Server: pre-forked workers (spawned on Windows), each running a non-blocking selector loop (epoll on
Linux, kqueue on macOS, select on Windows). Handlers are plain sync functions: they run inline on the
loop (fastest; must not block) or, marked @threaded, on the worker's thread pool. Production guards:
request size and header limits, strict request parsing (rejects request smuggling patterns), chunked
request bodies, Expect: 100-continue, idle / request / write timeouts, connection cap, per-worker
memory budget, graceful shutdown on SIGTERM/SIGINT, restart of crashed workers, a watchdog that
replaces hung workers, buffered access log.

Put TLS in front (nginx, Caddy, a load balancer); this server speaks HTTP/1.1 only.
"""
import errno
import json as _jsonlib
import logging
import os
import re
import select
import selectors
import signal
import socket
import sys
import threading
import time
from urllib.parse import quote, unquote, unquote_to_bytes

__all__ = ["Hayabusa", "Context", "HTTPException", "Push", "UploadFile", "serve", "threaded", "upgradeWebSocket",
           "WebSocket", "WSEvent"]

_JSON_BY_TYPE = {}  # exact type -> its converter, learned on first sight: one dict lookup per value from then on


def _json_default(o):
    """JSON for values the ORM returns: datetime/date/time -> ISO 8601, Decimal -> string (exact), UUID -> string,
    bytes -> base64, model instances -> their fields"""
    conv = _JSON_BY_TYPE.get(type(o))
    if conv is not None:
        return conv(o)
    to_dict = getattr(o, "to_dict", None)
    if to_dict is not None:  # first: a list of model instances calls this once per row
        return to_dict()
    import datetime, decimal, uuid, base64
    if isinstance(o, (datetime.datetime, datetime.date, datetime.time)):
        conv = _isoformat
    elif isinstance(o, (decimal.Decimal, uuid.UUID)):
        conv = str
    elif isinstance(o, (bytes, bytearray, memoryview)):
        conv = _b64
    else:
        raise TypeError("Object of type %s is not JSON serializable" % type(o).__name__)
    if len(_JSON_BY_TYPE) < 256:  # (types are few; the cap only bounds a program that makes them on the fly)
        _JSON_BY_TYPE[type(o)] = conv
    return conv(o)


def _isoformat(o):
    return o.isoformat()


def _b64(o):
    import base64
    return base64.b64encode(bytes(o)).decode()


try:
    import orjson as _orjson

    def _dumps(o):
        return _orjson.dumps(o, default=_json_default)
except ImportError:
    _enc = _jsonlib.JSONEncoder(separators=(",", ":"), ensure_ascii=False, default=_json_default).encode
    from json.encoder import c_make_encoder as _c_enc, encode_basestring as _enc_str

    if _c_enc is None:
        def _dumps(o):
            return _enc(o).encode()
    else:
        # JSONEncoder.encode() builds this C encoder anew on every call; built once it is 3x faster. It has no
        # circular-reference check (that needs a fresh dict per call), so on RecursionError the stdlib encoder
        # runs again to raise what it would have: ValueError for a cycle, RecursionError for deep nesting.
        _cenc = _c_enc(None, _json_default, _enc_str, None, ":", ",", False, False, True)

        def _dumps(o):
            try:
                return "".join(_cenc(o, 0)).encode()
            except RecursionError:
                return _enc(o).encode()

try:  # optional Rust fast path (pip install hayabusa-core); HAYABUSA_CORE=0 turns it off
    if os.environ.get("HAYABUSA_CORE") == "0":
        raise ImportError
    import hayabusa_core as _core
    _Fast = _core.Fast
    _unmask_native = getattr(_core, "unmask", None)  # an older core lacks the newer functions: use Python for them
except ImportError:
    _Fast = _unmask_native = None

log = logging.getLogger("hayabusa")
if not log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(process)d] %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)

# static files up to this size are read on the event loop; bigger ones stream from the thread pool. Inline, a 3 MB
# file held the loop (and every other connection of the worker) for 1.75 ms
_STATIC_INLINE = 256 << 10
_RANGE = re.compile(r"([0-9]{0,18})\s*-\s*([0-9]{0,18})$").match  # one byte range: "0-99", "500-", "-500"


def _byte_ranges(header, size):
    """Range header -> [(start, end), ...] satisfiable spans, inclusive; [] = none satisfiable (416);
    None = ignore it and send the whole file: absent, malformed, over 16 ranges, or (overlapping) more bytes
    than the file itself, which RFC 9110 lets a server refuse to stop amplification."""
    unit, eq, specs = header.partition("=")
    if not eq or unit.strip().lower() != "bytes":
        return None
    specs = [p.strip() for p in specs.split(",") if p.strip()]
    if not specs or len(specs) > 16:
        return None
    spans = []
    for p in specs:
        m = _RANGE(p)
        if not m:
            return None
        a, b = m.groups()
        if not (a or b) or (a and b and int(b) < int(a)):  # "-" and "5-2" are malformed
            return None
        if a:
            start, end = int(a), min(int(b), size - 1) if b else size - 1
        else:  # "-N": the last N bytes
            start, end = max(size - int(b), 0), size - 1 if int(b) else -1
        if start <= end:
            spans.append((start, end))
    if sum(e - s + 1 for s, e in spans) > size:
        return None
    return spans
def _ignores_case(root):
    """-> whether the filesystem under root may ignore letter case (macOS, Windows): then /static/PRIVATE/x
    finds private/x past middleware scoped to /static/private/*. Unsure (no letters to try) counts as yes."""
    try:
        names = [n for n in os.listdir(root) if n.swapcase() != n]
    except OSError:
        names = []
    probe = os.path.join(root, names[0]) if names else root
    if probe.swapcase() == probe:
        return True
    try:
        return os.path.samefile(probe, os.path.join(os.path.dirname(probe), os.path.basename(probe).swapcase())
                                if names else probe.swapcase())
    except OSError:
        return False


def _exact_case(root, rel):
    """-> whether every segment of rel under root is spelled as on disk, letter case included"""
    cur = root
    for part in rel.split("/"):
        if not part:
            continue
        if part not in os.listdir(cur):
            return False
        cur = os.path.join(cur, part)
    return True


def _etag_in(header, etag):
    """If-None-Match `header` matches `etag`: "*", or any tag in its list, W/ ignored (weak comparison, RFC 9110 13.1.2)"""
    if header.strip() == "*":
        return True
    return any(t.strip().removeprefix("W/") == etag for t in header.split(","))


# web file types, so a misconfigured OS registry (Windows) or an older Python cannot send .js as text/plain under nosniff
_MIME = {".html": "text/html", ".htm": "text/html", ".css": "text/css", ".js": "text/javascript", ".mjs": "text/javascript",
         ".json": "application/json", ".map": "application/json", ".webmanifest": "application/manifest+json",
         ".xml": "application/xml", ".txt": "text/plain", ".csv": "text/csv", ".md": "text/markdown",
         ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".webp": "image/webp", ".avif": "image/avif", ".ico": "image/x-icon", ".woff": "font/woff",
         ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf", ".wasm": "application/wasm",
         ".pdf": "application/pdf", ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg",
         ".m4a": "audio/mp4", ".ogg": "audio/ogg", ".wav": "audio/wav", ".zip": "application/zip"}


def _encoding_q(header, coding):
    """the q Accept-Encoding gives `coding`: listed (x-gzip counts as gzip), or else *, or else 0"""
    q = {}
    for item in header.lower().split(","):
        name, _, params = item.partition(";")
        m = re.search(r"q\s*=\s*([^;\s]*)", params)  # a malformed q value counts as 0
        try:
            q[name.strip()] = float(m.group(1)) if m else 1.0
        except ValueError:
            q[name.strip()] = 0.0
    for name in (coding, "x-" + coding, "*"):
        if name in q:
            return q[name]
    return 0.0


_REASON = {100: b"Continue", 200: b"OK", 201: b"Created", 202: b"Accepted", 204: b"No Content",
           206: b"Partial Content", 416: b"Range Not Satisfiable",
           301: b"Moved Permanently", 302: b"Found", 303: b"See Other", 304: b"Not Modified",
           307: b"Temporary Redirect", 308: b"Permanent Redirect", 400: b"Bad Request",
           401: b"Unauthorized", 403: b"Forbidden", 404: b"Not Found", 405: b"Method Not Allowed",
           408: b"Request Timeout", 409: b"Conflict", 413: b"Content Too Large", 415: b"Unsupported Media Type",
           422: b"Unprocessable Content", 429: b"Too Many Requests", 431: b"Request Header Fields Too Large",
           500: b"Internal Server Error", 501: b"Not Implemented", 503: b"Service Unavailable",
           505: b"HTTP Version Not Supported"}

_TEXT = b"text/plain; charset=UTF-8"
_JSON = b"application/json"
_HTML = b"text/html; charset=UTF-8"
_BIN = b"application/octet-stream"

_BAD_TARGET = re.compile(rb"[\x00-\x20\x7f-\xff]").search  # request targets are ASCII (RFC 3986)
_HEX = re.compile(rb"[0-9a-fA-F]{1,16}").fullmatch
_BAD_HEADER_LINE = re.compile(rb"\r\n(?![!#$%&'*+.^_`|~0-9A-Za-z-]+:)").search  # name must be a token, then ':' at once
_CTL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]").search  # NUL and other controls (CR/LF are checked separately)
_CTL_ANY = re.compile(rb"[\x00-\x1f\x7f]").search
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+").fullmatch  # header names (RFC 9110 token)
_BAD_VALUE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]").search    # CR/LF/controls: header injection
_COOKIE_VALUE = re.compile(r"[!#-+\--:<-\[\]-~]*").fullmatch    # RFC 6265 cookie-octet
_COOKIE_ATTR = re.compile(r"[ -:<-~]+").fullmatch                # printable ASCII but ;


class HTTPException(Exception):
    """raise HTTPException(404, "no such user") from a handler or middleware."""
    ctype = _TEXT  # content type of the message; schema.ValidationError answers in JSON

    def __init__(self, status=500, message=None):
        super().__init__(message)
        self.status = status
        self.message = message


# ---- response head helpers -------------------------------------------------
_PREFIX = {}
_date = [0, b""]


def _prefix(status, ctype):
    key = (status, ctype)
    p = _PREFIX.get(key)
    if p is None:
        p = b"HTTP/1.1 %d %s" % (status, _REASON.get(status, b"Unknown"))
        if ctype:
            p += b"\r\nContent-Type: " + ctype
        if len(_PREFIX) < 1024:
            _PREFIX[key] = p
    return p


def _date_hdr():
    now = int(time.time())
    if now != _date[0]:
        _date[0] = now
        _date[1] = b"\r\nDate: " + time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(now)).encode() + b"\r\n\r\n"
    return _date[1]


_date_hdr()  # never empty: _fast reads _date[1] without calling this


def _error(status, close=True):
    body = _REASON.get(status, b"Error")
    return b"%s\r\nContent-Length: %d%s%s%s" % (
        _prefix(status, _TEXT), len(body), b"\r\nConnection: close" if close else b"", _date_hdr(), body)


# ---- request / context -------------------------------------------------------
class Req:
    __slots__ = ("method", "path", "raw_query", "_head", "body", "_params", "_headers", "_q")

    def __init__(self, method, path, raw_query, head, body, params):
        self.method = method
        self.path = path
        self.raw_query = raw_query
        self._head = head
        self.body = body
        self._params = params
        self._headers = None
        self._q = None

    def param(self, name=None):
        """c.req.param("id") -> str or None; c.req.param() -> dict of all path params"""
        return self._params if name is None else self._params.get(name)

    def _queries(self):
        q = self._q
        if q is None:
            q = {}
            if self.raw_query:
                for pair in self.raw_query.split("&"):
                    if pair:
                        k, _, v = pair.partition("=")
                        q.setdefault(unquote(k.replace("+", " ")), []).append(unquote(v.replace("+", " ")))
            self._q = q
        return q

    def query(self, name=None):
        """c.req.query("q") -> first value or None; c.req.query() -> dict of first values"""
        q = self._queries()
        if name is None:
            return {k: v[0] for k, v in q.items()}
        v = q.get(name)
        return v[0] if v else None

    def queries(self, name):
        return self._queries().get(name, [])

    def header(self, name=None):
        """c.req.header("Content-Type") -> str or None (case-insensitive); c.req.header() -> dict"""
        h = self._headers
        if h is None:
            h = {}
            for line in self._head.split(b"\r\n")[1:]:
                k, _, v = line.partition(b":")
                k = k.strip().lower().decode("latin-1")
                v = v.strip().decode("latin-1")
                # repeated Cookie lines (HTTP/2 proxies split them) join with "; " (RFC 9113 8.2.3), others with ", "
                h[k] = h[k] + ("; " if k == "cookie" else ", ") + v if k in h else v
            self._headers = h
        return h if name is None else h.get(name.lower())

    def cookie(self, name=None):
        """c.req.cookie("sid") -> str or None; c.req.cookie() -> dict of all cookies"""
        jar = {}
        for pair in (self.header("cookie") or "").split(";"):
            k, eq, v = pair.partition("=")
            if eq:
                jar.setdefault(k.strip(), v.strip().strip('"'))
        return jar if name is None else jar.get(name)

    def text(self):
        return self.body.decode("utf-8", "replace")

    def json(self):
        try:
            return _jsonlib.loads(self.body)
        except (ValueError, RecursionError):  # RecursionError: nested deeper than the parser goes
            raise HTTPException(400, "invalid JSON body") from None

    def parseBody(self, multi=False):
        """form body -> dict. urlencoded fields are str; multipart files are UploadFile
        (filename is reduced to its base name; still treat it as untrusted). A field sent more than once keeps
        its last value; multi=True gives every field as a list of all its values (checkboxes, multi-selects)."""
        ct = self.header("content-type") or ""
        if ct.startswith("multipart/form-data"):
            pairs = _parse_multipart(ct, self.body)
        elif not ct.startswith("application/x-www-form-urlencoded"):
            raise HTTPException(415, "expected a form body")
        elif self.body.count(b"&") >= 10_000:  # counted before parsing: 10 MB of "a=&" took 1.3 s and 480 MB
            raise HTTPException(413, "too many form fields")
        else:
            pairs = [(unquote(k.replace("+", " ")), unquote(v.replace("+", " ")))
                     for k, _, v in (pair.partition("=") for pair in self.body.decode("latin-1").split("&") if pair)]
        if not multi:
            return dict(pairs)
        out = {}
        for k, v in pairs:
            out.setdefault(k, []).append(v)
        return out


class UploadFile:
    __slots__ = ("filename", "content_type", "data")

    def __init__(self, filename, content_type, data):
        self.filename, self.content_type, self.data = filename, content_type, data

    def __repr__(self):
        return "UploadFile(%r, %r, %d bytes)" % (self.filename, self.content_type, len(self.data))


def _parse_multipart(ct, body, max_parts=1000):
    from email import policy
    from email.parser import BytesParser
    if "boundary=" not in ct:
        raise HTTPException(400, "multipart body without boundary")
    boundary = ct.split("boundary=", 1)[1].split(";", 1)[0].strip().strip('"')
    # counted before parsing: the email parser costs seconds on a body of many tiny parts
    delim = b"--" + boundary.encode("latin-1")
    if body.count(delim) > max_parts + 1:  # + 1: the closing delimiter
        raise HTTPException(413, "too many multipart parts")
    # split on the delimiter ourselves; only each part's small header block goes to the email parser, which
    # spends time on every line: a whole 10 MB body of newlines held the worker (and the GIL) for 4 s
    start = body.find(delim)
    segs = body[start + len(delim):].split(b"\r\n" + delim) if boundary and start >= 0 else []
    if len(segs) < 2 or not segs[-1].startswith(b"--") or (start and body[start - 2:start] != b"\r\n"):
        raise HTTPException(400, "malformed multipart body")  # no delimiter, no closing one, or junk before the first
    headers = BytesParser(policy=policy.HTTP)
    out = []  # (name, value) in the order sent
    for seg in segs[:-1]:
        eol = seg.find(b"\r\n")
        if eol < 0 or seg[:eol].strip(b" \t"):  # only transport padding may follow a delimiter on its line
            raise HTTPException(400, "malformed multipart body")
        rest = seg[eol + 2:]
        if rest.startswith(b"\r\n"):  # a part without headers
            head, data = b"", rest[2:]
        else:
            sep = rest.find(b"\r\n\r\n")
            if sep < 0:
                raise HTTPException(400, "malformed multipart body")
            head, data = rest[:sep], rest[sep + 4:]
        part = headers.parsebytes(head + b"\r\n\r\n", headersonly=True)
        if part.defects:
            raise HTTPException(400, "malformed multipart body")
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        if filename is not None:
            base = filename.replace("\\", "/").rsplit("/", 1)[-1]
            out.append((name, UploadFile("" if base in (".", "..") else base, part.get_content_type(), data)))  # "..": the parent folder
        else:
            try:
                out.append((name, data.decode(part.get_content_charset() or "utf-8", "replace")))
            except LookupError:  # a charset Python does not know, from the client: not a 500
                out.append((name, data.decode("utf-8", "replace")))
    return out


class Context:
    __slots__ = ("req", "app", "_status", "_hdrs", "_vars", "_res", "error")

    def __init__(self, req, app=None):
        self.req = req
        self.app = app
        self._status = 200
        self._hdrs = None
        self._vars = None
        self._res = None
        self.error = None

    def status(self, code):
        self._status = code

    def header(self, name, value):
        """add a response header; also works from middleware after next()"""
        value = str(value)
        if not _TOKEN(name) or _BAD_VALUE(value):
            raise ValueError("invalid response header %r" % name)
        line = b"\r\n%s: %s" % (name.encode(), value.encode("latin-1"))
        if self._hdrs is None:
            self._hdrs = [line]
        else:
            self._hdrs.append(line)

    def cookie(self, name, value, max_age=None, path="/", domain=None, secure=False, http_only=True,
               same_site="Lax"):
        """set a cookie. max_age is in seconds; max_age=0 deletes it. The value must be cookie-safe ASCII
        (no spaces, quotes, commas, semicolons): encode anything else first (see middleware.session)."""
        if not _TOKEN(name) or not _COOKIE_VALUE(value):
            raise ValueError("invalid cookie %r" % name)
        for attr in (path, domain, same_site):  # a ; would add attributes (Domain=, SameSite=None) of its own
            if attr and not _COOKIE_ATTR(attr):
                raise ValueError("invalid cookie attribute %r" % attr)
        v = "%s=%s; Path=%s" % (name, value, path)
        if max_age is not None:
            v += "; Max-Age=%d" % max_age
        if domain:
            v += "; Domain=" + domain
        if secure:
            v += "; Secure"
        if http_only:
            v += "; HttpOnly"
        if same_site:
            v += "; SameSite=" + same_site
        self.header("Set-Cookie", v)

    def set(self, key, value):
        if self._vars is None:
            self._vars = {}
        self._vars[key] = value

    def get(self, key, default=None):
        return self._vars.get(key, default) if self._vars else default

    @property
    def var(self):
        return self._vars or {}

    def _out(self, body, ctype, status, headers):
        if headers:
            for k, v in headers.items():
                self.header(k, v)
        return (status or self._status, body, ctype)

    def text(self, s, status=None, headers=None):
        return self._out(s.encode(), _TEXT, status, headers)

    def json(self, obj, status=None, headers=None):
        return self._out(_dumps(obj), _JSON, status, headers)

    def html(self, s, status=None, headers=None):
        return self._out(s.encode(), _HTML, status, headers)

    def render(self, name, /, **values):
        """render a file from the app's templates directory: c.render("index.html", title="Home").
        For another status call c.status(404) first."""
        return (self._status, self.app.templates.render(name, **values).encode(), _HTML)

    def body(self, data, status=None, headers=None, content_type="application/octet-stream"):
        return self._out(data, _ctype(content_type), status, headers)

    def stream(self, iterable, content_type="text/plain; charset=UTF-8", status=None, headers=None, length=None):
        """stream a generator of str/bytes chunks (chunked transfer encoding; with length=, the exact byte count,
        a Content-Length instead: then the generator must yield exactly that many bytes, or raise to drop the connection).
        Chunks are pulled on the worker's thread pool (listen(threads=), default 512), so a generator may
        wait (sleep, poll, block on I/O) without stalling other requests. Code inside it runs on a
        thread: use thread-safe resources (the ORM gives each thread its own connection)."""
        return self._out(iterable if length is None else _Sized(iterable, length), _ctype(content_type), status, headers)

    def push(self, content_type="text/event-stream", status=None, headers=None):
        """a response sent piece by piece as things happen, for server-sent events: keep the returned Push, return it
        from the handler, and call ch.send(data) from any thread; ch.close() ends it. Unlike c.stream() it holds no
        thread while it waits, so a worker keeps thousands open. ch.on_close is called once it has ended or the
        client has left."""
        if headers:
            for k, v in headers.items():
                self.header(k, v)
        return Push(status or self._status, _ctype(content_type))

    def redirect(self, location, status=302):
        # non-ASCII (a path or query from the request) percent-encoded as UTF-8: it was a 500, or a raw Latin-1 byte.
        # Everything a URL may hold stays as given, % too, so an already encoded URL is unchanged
        self.header("Location", quote(location, safe="!#$%&'()*+,/:;=?@[]~"))
        return (status, b"", None)

    def notFound(self):
        raise HTTPException(404)

    def newResponse(self, body, status=None, headers=None):
        if type(body) is str:
            body = body.encode()
        return self._out(body or b"", None if body == b"" else _BIN, status, headers)


class Push:
    """the body c.push() returns. send(data) and close() may be called from any thread; closed is true once the
    response has ended or the client has left, and send() then returns False. on_close: a function called once
    then (with no arguments), to forget the channel."""

    def __init__(self, status, ctype):
        self.status, self.ctype = status, ctype
        self.on_close = None
        self.closed = False
        self._lock = threading.Lock()
        self._st = self._hub = None
        self._early = []      # what was sent before the response head went out
        self._chunked = True  # (HTTP/1.0 has no chunked encoding: there the end of the body is the close)
        self._done = False    # the end is queued: drop the connection once it is sent
        self._gone_ = False

    def _frame(self, data):
        return b"%x\r\n%s\r\n" % (len(data), data) if self._chunked else data

    def send(self, data):
        data = data.encode() if isinstance(data, str) else bytes(data)
        with self._lock:
            if self.closed:
                return False
            if self._hub is None:
                self._early.append(data)
                return True
            if data:  # under the lock: a close() in between would queue the end of the body first
                self._hub.write(self._st, self._frame(data))
        return True

    def close(self):
        with self._lock:
            if self.closed:
                return
            self.closed = True
            hub = self._hub
        if hub is not None and not hub.later(self._finish):
            self._finish()

    def _attach(self, st, hub):
        """(loop) the response head is out: from now on pieces go straight to the connection"""
        with self._lock:
            self._st, self._hub = st, hub
            early, self._early = self._early, []
            closed = self.closed
        for data in early:
            if data:
                hub.write(st, self._frame(data))
        if closed:
            self._finish()

    def _finish(self):
        """(loop) send the end, then let the connection go"""
        st, hub = self._st, self._hub
        if self._done or self._gone_:
            return
        self._done = True
        if self._chunked:
            hub.write(st, b"0\r\n\r\n")
        hub.drain()
        if not st.pend:
            hub.dead.append(st)

    def _gone(self):
        """the response has ended or the client has left"""
        with self._lock:
            self.closed = True
            if self._gone_:
                return
            self._gone_ = True
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:
                log.exception("Push on_close failed")


def _ctype(content_type):
    if _BAD_VALUE(content_type):  # CR/LF would start a header of the client's choosing
        raise ValueError("invalid content type %r" % content_type)
    return content_type.encode("latin-1")


class _Sized:
    """a c.stream() body whose total length is known up front: sent with Content-Length, not chunked"""
    __slots__ = ("it", "length")

    def __init__(self, it, length):
        self.it, self.length = it, length

    def __iter__(self):
        return iter(self.it)


def _norm(r):
    """handler/middleware return value -> (status, body bytes, content type bytes)"""
    t = type(r)
    if t is tuple:
        return r
    if t is str:
        return (200, r.encode(), _TEXT)
    if t is dict or t is list:
        return (200, _dumps(r), _JSON)
    if t is bytes:
        return (200, r, _BIN)
    if t is Push:
        return (r.status, r, r.ctype)
    raise TypeError("handler must return c.text()/c.json()/c.html()/c.body(), got %s" % t.__name__)


# ---- routing -------------------------------------------------------------------
_PARAM = re.compile(r":(\w+)(\{(?:[^{}]|\{[^{}]*\})+\})?|\*")  # constraints may hold {m,n} quantifiers


def _compile(path):
    """'/users/:id{[0-9]+}/files/*' -> regex with named groups; None for static paths"""
    if ":" not in path and "*" not in path:
        return None
    out, pos = ["^"], 0
    for m in _PARAM.finditer(path):
        out.append(re.escape(path[pos:m.start()]))
        if m.group(0) == "*":
            out.append("(?:.*)")
        else:
            out.append("(?P<%s>%s)" % (m.group(1), m.group(2)[1:-1] if m.group(2) else "[^/]+"))
        pos = m.end()
    out.append(re.escape(path[pos:]) + r"\Z")  # not "$": that also matches before a final newline
    return re.compile("".join(out))


_NO_ROUTES = ({}, ())


def _first_segment(path):
    """'/users/:id' -> 'users', the first segment every path the route matches has; None when it varies ('/:x/y')"""
    seg, slash, _ = path[1:].partition("/")
    return seg if path[:1] == "/" and slash and ":" not in seg and "*" not in seg else None


def _mw_matches(pat, path):
    if pat is None or pat == "*" or pat == path:
        return True
    if pat.endswith("/*"):
        base = pat[:-2]
        return path == base or path.startswith(base + "/")
    return False


def threaded(fn):
    """@threaded: run this handler (and its middleware) on the worker's thread pool instead of the event
    loop, so it may block (database queries, HTTP calls, sleep) without stalling the worker's other
    connections. Inline handlers are faster; use them for work that never waits."""
    fn._threaded = True
    return fn


class _Job:
    """a @threaded request parked in st.stream until a pool thread runs it"""
    __slots__ = ("app", "route", "method", "target", "ver", "close", "head", "body", "queued", "token", "expired")

    def __init__(self):
        self.expired = False
        self.token = [None]  # whoever pops it answers the request: a pool thread, or the loop with a 503

    def claim(self):
        try:
            self.token.pop()  # atomic: exactly one caller wins
            return True
        except IndexError:
            return False

    def __call__(self):
        """-> (response bytes, body iterator or None, chunked?, close?)"""
        app, method = self.app, self.method
        if time.monotonic() - self.queued > app._queue_timeout:
            # every pool thread was busy for so long that the client has given up: shed the request
            # instead of doing work nobody waits for (this is how an overloaded server recovers)
            self.expired = True
            status, rbody, ctype, extra = 503, b"Service Unavailable", _TEXT, b"\r\nRetry-After: 5"
        else:
            status, rbody, ctype, extra = app._run(self.route, method, self.head, self.body)
        if status == 101:
            status, rbody, ctype, extra = 500, b"WebSocket routes cannot be @threaded", _TEXT, b""
        if app.access_log:
            app._logbuf.append(b"%s %s %d %d\n" % (method, self.target, status, len(rbody) if type(rbody) is bytes else 0))
        return app._respond(method, self.ver, self.close or app._stop_flag[0], status, rbody, ctype, extra)


def _end_stream(it):
    """the client left before a body was sent: run a generator's finally blocks, tell a Push (its on_close).
    A _Job is a request not run yet: its .close is a bool, and there is nothing to end."""
    if type(it) is Push:
        it._gone()
    elif type(it) is not _Job and hasattr(it, "close"):
        it.close()


class Hayabusa:
    def __init__(self, root=None, threaded=False, debug=None):
        """root: directory that relative template and static paths resolve against (default: the directory
        of the file that creates the app). threaded=True runs every handler on the thread pool, as if each
        were marked @threaded. debug (default: env HAYABUSA_DEBUG=1) reloads changed templates and puts
        tracebacks in 500 responses: never enable it in production."""
        if root is None:
            f = sys._getframe(1).f_globals.get("__file__")
            root = os.path.dirname(os.path.abspath(f)) if f else os.getcwd()
        self.root = root
        self.threaded = threaded
        self.debug = os.environ.get("HAYABUSA_DEBUG") == "1" if debug is None else debug
        self._templates = None
        self._routes = []   # (METHOD, path, handler)
        self._mws = []      # (pattern or None, fn)
        self._not_found = _default_not_found
        self._on_error = _default_on_error
        self._frozen = None
        self._pooled = frozenset()
        self.access_log = False
        self._logbuf = []
        self._stop_flag = [False]
        self._worker_stats = {}
        self._metrics = None

    def worker_stats(self):
        """Latest per-worker snapshot, refreshed on the one-second sweep. Empty before the first sweep."""
        return self._worker_stats.copy()

    @property
    def templates(self):
        """the app's template directory (<root>/templates); assign a hayabusa.templates.Templates to change it"""
        if self._templates is None:
            from .templates import Templates
            self._templates = Templates(os.path.join(self.root, "templates"), reload=self.debug)
        return self._templates

    @templates.setter
    def templates(self, t):
        self._templates = t

    def static(self, prefix, directory, max_age=3600, immutable=False, fallback=None):
        """serve files under `directory` (relative to the app root) at `prefix`: app.static("/static", "static").
        Sends ETag / Last-Modified / Cache-Control and answers If-None-Match or If-Modified-Since with 304. Range gets 206, several ranges as multipart/byteranges (If-Range honoured). A fresh
        `name.br` or `name.gz` next to a file is sent instead, with Content-Encoding, to clients that accept it. A folder
        serves its index.html (a path without the trailing slash is redirected to it); there are no listings. Dot-files and paths that leave the
        directory get 404. Files up to 256 KB are read inline (a pool hop costs more than a page-cache read),
        larger bodies stream from the thread pool. For heavy static traffic use a CDN or the proxy.
        immutable=True: for fingerprinted build output (app.3f9a1c.js): files are cached for a year, HTML is
        revalidated every time (no-cache). fallback="index.html": a missing path whose last segment has no dot
        (a client-side route like /settings/profile, not a missing asset) gets that file, for single-page apps."""
        import mimetypes
        from email.utils import mktime_tz, parsedate_tz
        root = os.path.realpath(os.path.join(self.root, directory))
        prefix = prefix.rstrip("/")
        cache = "public, max-age=31536000, immutable" if immutable else "public, max-age=%d" % max_age
        fallback = os.path.realpath(os.path.join(root, fallback)) if fallback else None

        resolved = {}  # request path -> (expiry, real file path, its .br/.gz siblings): skips realpath for a second
        check_case = _ignores_case(root)

        def resolve(c, rel):
            """-> the real file path, or a redirect response; raises OSError / ValueError for a 404"""
            full = os.path.realpath(os.path.join(root, rel))
            if (any(part.startswith(".") for part in rel.split("/"))
                    or os.path.commonpath((root, full)) != root
                    or check_case and not _exact_case(root, rel)):  # (missing parts: listdir raises OSError)
                raise OSError
            if os.path.isdir(full):  # a folder: its index.html, never a listing
                full = os.path.realpath(os.path.join(full, "index.html"))
                if os.path.commonpath((root, full)) != root or not os.path.isfile(full):
                    raise OSError
                if not c.req.path.endswith("/"):  # so relative links in the page resolve inside the folder
                    loc = quote("/" + c.req.path.lstrip("/") + "/")  # one leading slash: never "//host"
                    return c.redirect(loc + ("?" + c.req.raw_query if c.req.raw_query else ""), 301)
            elif rel.endswith("/") or not os.path.isfile(full):  # "x.txt/" would pass middleware on exactly "x.txt"
                raise OSError
            return full

        def serve_file(c):
            now = time.monotonic()
            hit = resolved.get(c.req.path)
            if hit is not None and hit[0] > now:
                _, full, sides = hit
            else:
                rel = c.req.path[len(prefix) + 1:]
                # a separator on Windows: /a\b would reach a/b past middleware scoped to /a/*; so would /x//a/b past /x/a/*
                if "\\" in rel or "//" in c.req.path:
                    raise HTTPException(404)
                try:
                    full = resolve(c, rel)
                    if type(full) is tuple:  # a redirect
                        return full
                except (OSError, ValueError):  # missing, a folder without index.html, outside the root, a NUL in the name
                    if not fallback or "." in rel.rsplit("/", 1)[-1]:
                        raise HTTPException(404) from None
                    full = fallback  # not cached: client-side routes are unbounded
                sides = []
                for side_ext, coding in ((".br", "br"), (".gz", "gzip")):  # precompressed siblings inside the root
                    side = os.path.realpath(full + side_ext)
                    try:
                        if os.path.commonpath((root, side)) == root and os.path.isfile(side):
                            sides.append((side_ext, coding, side))
                    except ValueError:  # another drive
                        pass
                if full is not fallback:
                    if len(resolved) >= 4096:  # shortcut: forget everything rather than track recency
                        resolved.clear()
                    resolved[c.req.path] = (now + 1.0, full, sides)
            try:
                f = open(full, "rb")
            except OSError:  # removed or replaced since it was resolved
                resolved.pop(c.req.path, None)
                raise HTTPException(404) from None
            src, ext = full, ""
            if sides:  # a fresh sibling (no older than the file) the client accepts: highest q wins, br on a tie
                c.header("Vary", "Accept-Encoding")
                ae, mtime0, best = c.req.header("accept-encoding") or "", os.fstat(f.fileno()).st_mtime, 0.0
                for side_ext, coding, side in sides:
                    q = _encoding_q(ae, coding)
                    try:
                        if q > best and os.stat(side).st_mtime >= mtime0:
                            best, src, ext, enc = q, side, side_ext, coding
                    except OSError:  # gone since it was resolved
                        pass
                if ext:
                    try:
                        g = open(src, "rb")
                        f.close()
                        f = g
                        c.header("Content-Encoding", enc)
                    except OSError:
                        src, ext = full, ""
            with f:
                info = os.fstat(f.fileno())
                etag = '"%x-%x%s"' % (info.st_mtime_ns, info.st_size, ext.replace(".", "-"))
                c.header("ETag", etag)
                c.header("Cache-Control", "no-cache" if immutable and full.endswith((".html", ".htm")) else cache)
                c.header("X-Content-Type-Options", "nosniff")
                mtime = int(info.st_mtime)
                lastmod = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(mtime))
                c.header("Last-Modified", lastmod)
                inm = c.req.header("if-none-match")
                if inm and _etag_in(inm, etag):
                    return (304, b"", None)
                ims = None if inm else parsedate_tz(c.req.header("if-modified-since") or "")  # RFC 9110: ETag wins
                try:
                    if ims and mtime <= mktime_tz(ims):
                        return (304, b"", None)
                except (OverflowError, ValueError):  # a date out of range: ignore the header
                    pass
                ctype = (_MIME.get(os.path.splitext(full)[1].lower()) or mimetypes.guess_type(full)[0]
                         or "application/octet-stream")
                if ctype.startswith("text/") or ctype in ("application/javascript", "application/json",
                                                          "application/manifest+json", "application/xml"):
                    ctype += "; charset=UTF-8"
                c.header("Accept-Ranges", "bytes")
                size, status, tail = info.st_size, 200, b""
                spans = None
                if_range = c.req.header("if-range")
                # a date only counts as a strong validator once the file is a second old (RFC 9110 8.8.2.2)
                if if_range in (None, etag) or (if_range == lastmod and time.time() - info.st_mtime >= 1):
                    spans = _byte_ranges(c.req.header("range") or "", size)
                if spans == []:
                    c.header("Content-Range", "bytes */%d" % size)
                    return (416, b"", None)
                parts = [(b"", 0, size)]  # (part head, start, length)
                if spans:
                    status = 206
                    if len(spans) == 1:
                        (s, e), = spans
                        c.header("Content-Range", "bytes %d-%d/%d" % (s, e, size))
                        parts = [(b"", s, e - s + 1)]
                    else:
                        boundary = os.urandom(12).hex().encode()
                        parts = [(b"%s--%s\r\nContent-Type: %s\r\nContent-Range: bytes %d-%d/%d\r\n\r\n" % (
                            b"\r\n" if i else b"", boundary, ctype.encode(), s, e, size), s, e - s + 1)
                            for i, (s, e) in enumerate(spans)]
                        tail = b"\r\n--%s--\r\n" % boundary
                        ctype = "multipart/byteranges; boundary=" + boundary.decode()

                def chunks(fh):
                    for head, start, left in parts:
                        if head:
                            yield head
                        fh.seek(start)
                        while left:
                            piece = fh.read(min(left, 1 << 18))
                            if not piece:  # the file shrank mid-send: fail rather than send a short body
                                raise OSError("%s changed while it was being sent" % src)
                            left -= len(piece)
                            yield piece
                    if tail:
                        yield tail
                total = sum(len(h) + n for h, _, n in parts) + len(tail)
                if total <= _STATIC_INLINE:
                    if len(parts) == 1:  # one piece: read it as it is, without joining copies
                        f.seek(parts[0][1])
                        data = f.read(total)
                        if len(data) < total:
                            raise OSError("%s changed while it was being sent" % src)
                    else:
                        data = b"".join(chunks(f))
                    return c.body(data, status=status, content_type=ctype)

            def stream():  # big body: stream it, never hold it whole in memory
                with open(src, "rb") as fh:
                    yield from chunks(fh)
            return c.stream(stream(), content_type=ctype, status=status, length=total)
        if prefix:
            self.get(prefix, serve_file)  # "/static" itself: redirects to "/static/" when it has an index.html
        return self.get(prefix + "/*", serve_file)

    # -- registration: app.get(path, handler) or @app.get(path) --
    def on(self, methods, path, handler=None):
        if isinstance(methods, str):
            methods = [methods]

        def add(fn):
            for m in methods:
                self._routes.append((m.upper(), path, fn))
            self._frozen = None
            return fn
        return add(handler) if handler is not None else add

    def get(self, path, handler=None): return self.on("GET", path, handler)
    def post(self, path, handler=None): return self.on("POST", path, handler)
    def put(self, path, handler=None): return self.on("PUT", path, handler)
    def patch(self, path, handler=None): return self.on("PATCH", path, handler)
    def delete(self, path, handler=None): return self.on("DELETE", path, handler)
    def options(self, path, handler=None): return self.on("OPTIONS", path, handler)
    def query(self, path, handler=None): return self.on("QUERY", path, handler)  # safe read with a body (RFC 9110 QUERY draft)
    def all(self, path, handler=None): return self.on("ALL", path, handler)

    def use(self, path_or_mw=None, mw=None):
        """app.use(mw), app.use("/api/*", mw), or as decorator: @app.use / @app.use("/api/*")"""
        if callable(path_or_mw) and mw is None:
            self._mws.append((None, path_or_mw))
            self._frozen = None
            return path_or_mw
        path = path_or_mw
        if path is not None and path != "*":
            base = path[:-2] if path.endswith("/*") else path
            # a route parameter or an inner wildcard would match no request: the middleware (an auth check?) would
            # never run. (A ":" inside a segment, "/a:b", is a literal one.)
            if "/:" in base or "*" in base:
                raise ValueError('middleware pattern %r: only "*", an exact path or "/prefix/*" are supported' % path)

        def add(fn):
            self._mws.append((path, fn))
            self._frozen = None
            return fn
        return add(mw) if mw is not None else add

    def route(self, prefix, sub):
        """mount a sub-app: app.route("/api", api). Register the sub-app's routes first."""
        prefix = prefix.rstrip("/")
        for pat, fn in sub._mws:
            self._mws.append((prefix + "/*" if pat in (None, "*") else prefix + pat, fn))
        for m, p, fn in sub._routes:
            self._routes.append((m, prefix + p if p != "/" else (prefix or "/"), fn))
        self._frozen = None
        return self

    def publish(self, topic, data):
        """send a WebSocket message to every socket subscribed to topic, in every worker. Thread-safe."""
        hub = getattr(self, "_hub", None)
        if hub is None:
            raise RuntimeError("publish() works inside a running server")
        hub.publish(topic, data)

    def notFound(self, fn):
        self._not_found = fn
        return fn

    def onError(self, fn):
        """fn(err, c) -> response"""
        self._on_error = fn
        return fn

    # -- dispatch --------------------------------------------------------------
    def _freeze(self):
        static, dyn = {}, {}
        for m, p, fn in self._routes:
            rx = _compile(p)
            mws = None if rx is None else self._route_mws(p, rx)
            for mm in ([m] if m != "ALL" else ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "QUERY"]):
                mb = mm.encode()
                if rx is None:
                    static.setdefault((mb, p.encode()), (fn, self._mws_for(p), p))
                else:
                    dyn.setdefault(mb, []).append((_first_segment(p), rx, fn, mws))
        # method -> ({first path segment: routes that may match it}, routes for any other first segment): a request
        # tries only the routes that can match it, in the order they were added (matching all of them took 57 us
        # per request for the last of 500)
        dynamic = {}
        for mb, rs in dyn.items():
            segs = {r[0] for r in rs if r[0] is not None}
            dynamic[mb] = ({s: [r[1:] for r in rs if r[0] is None or r[0] == s] for s in segs},
                           [r[1:] for r in rs if r[0] is None])
        # targets that are exactly a static path: no query, no %-escape to decode first
        exact = {k: v for k, v in static.items() if b"%" not in k[1] and b"?" not in k[1]}
        self._frozen = (static, dynamic, bool(self._mws), exact)
        self._pooled = {fn for _, _, fn in self._routes if getattr(fn, "_threaded", self.threaded)}
        return self._frozen

    def _mws_for(self, path):
        return tuple(fn for pat, fn in self._mws if _mw_matches(pat, path))

    def _route_mws(self, p, rx):
        """the middleware of a dynamic route, decided once where its pattern decides it: a tuple when every path it
        matches gets the same, else [(pattern, or None for always, fn)] to check per request. Checking every
        pattern on every request cost 10 us with 50 of them."""
        m = _PARAM.search(p)
        lit = p[:m.start()] if m else p  # every path the route matches starts with this
        out, fixed = [], True
        for pat, fn in self._mws:
            if pat is None or pat == "*" or (pat.endswith("/*") and lit.startswith(pat[:-1])):
                out.append((None, fn))
            elif pat.endswith("/*") and pat[:-2].startswith(lit) or not pat.endswith("/*") and pat.startswith(lit) and rx.match(pat):
                out.append((pat, fn))  # some of its paths only ("/:x/*" under "/api/*", "/users/:id" and "/users/7")
                fixed = False
        return tuple(fn for _, fn in out) if fixed else out

    def _chain(self, c, mws, i, handler):
        if i == len(mws):
            return _norm(handler(c))

        def next():
            c._res = self._chain(c, mws, i + 1, handler)
            return c._res
        r = mws[i](c, next)
        if r is None:
            if c._res is None:
                raise RuntimeError("middleware returned nothing and did not call next()")
            return c._res
        r = _norm(r)
        c._res = r
        return r

    def _dispatch(self, method, target):
        """-> (handler, middleware tuple, path str, raw query str, params dict)"""
        static, dynamic, has_mw, exact = self._frozen or self._freeze()
        hit = exact.get((method, target))
        if hit is not None:
            return hit[0], hit[1], hit[2], "", {}
        q = target.find(b"?")
        if q >= 0:
            raw, query = target[:q], target[q + 1:].decode("latin-1")
        else:
            raw, query = target, ""
        if b"%" in raw:
            raw = unquote_to_bytes(raw)
            if _CTL_ANY(raw):  # a decoded control character: never a real path, and it would forge log lines
                return _bad_path, (), raw.decode("latin-1"), query, {}
        hit = static.get((method, raw))
        if hit is not None:
            return hit[0], hit[1], raw.decode("utf-8", "replace"), query, {}
        path = raw.decode("utf-8", "replace")
        segs, rest = dynamic.get(method, _NO_ROUTES)
        for rx, fn, mws in segs.get(path[1:].partition("/")[0], rest) if segs else rest:
            m = rx.match(path)
            if m:
                if type(mws) is not tuple:
                    mws = tuple(f for pat, f in mws if pat is None or _mw_matches(pat, path))
                return fn, mws, path, query, m.groupdict()
        return self._not_found, (self._mws_for(path) if has_mw else ()), path, query, {}

    def _run(self, route, method, head, body):
        """run a _dispatch() result -> (status, body, ctype, extra header bytes)"""
        metrics = self._metrics
        if metrics is not None:
            started = time.monotonic()
        fn, mws, path, query, params = route
        c = Context(Req(method.decode(), path, query, head, body, params), self)
        try:
            res = self._chain(c, mws, 0, fn) if mws else fn(c)
            if type(res) is not tuple:
                res = _norm(res)
        except HTTPException as e:
            msg = e.message if e.message is not None else _REASON.get(e.status, b"Error").decode()
            res = (e.status, msg.encode(), e.ctype)
        except Exception as e:
            c.error = e
            try:
                res = _norm(self._on_error(e, c))
            except Exception:
                log.exception("onError handler failed")
                res = (500, b"Internal Server Error", _TEXT)
        if metrics is not None:
            elapsed = time.monotonic() - started
            with self._metrics_lock:
                metrics["handlers_total"] += 1
                metrics["handler_seconds_total"] += elapsed
                metrics["handler_5xx_total"] += int(res[0] >= 500)
        return res[0], res[1], res[2], b"".join(c._hdrs) if c._hdrs else b""

    def _respond(self, method, ver, close, status, rbody, ctype, extra):
        """-> (bytes to send now, body iterator or None, chunked?, close?)"""
        if type(rbody) is not bytes:  # c.stream(): send the head now, the body from the event loop
            n = rbody.length if type(rbody) is _Sized else None
            chunked = n is None and ver == b"HTTP/1.1"
            close = close or (n is None and not chunked)  # HTTP/1.0 has no chunked encoding: end of body = close
            framing = b"\r\nContent-Length: %d" % n if n is not None else b"\r\nTransfer-Encoding: chunked" if chunked else b""
            data = b"%s%s%s%s%s" % (_prefix(status, ctype), framing,
                                    extra, b"\r\nConnection: close" if close else b"", _date_hdr())
            if type(rbody) is Push:
                rbody._chunked = chunked
                if method == b"HEAD":
                    rbody._gone()
                    return data, None, chunked, close
                return data, rbody, chunked, close
            it = iter(rbody)
            if method == b"HEAD":
                if hasattr(it, "close"):
                    it.close()
                it = None
            return data, it, chunked, close
        if status < 200 or status == 204 or status == 304:
            return b"%s%s%s%s" % (_prefix(status, None), extra,
                                  b"\r\nConnection: close" if close else b"", _date_hdr()), None, False, close
        data = b"%s\r\nContent-Length: %d%s%s%s" % (
            _prefix(status, ctype), len(rbody), extra, b"\r\nConnection: close" if close else b"", _date_hdr())
        return (data if method == b"HEAD" else data + rbody), None, False, close

    def _fast(self, method, target, head, body):
        """what hayabusa_core.Fast calls with one plain keep-alive HTTP/1.1 request it has read and parsed.
        -> the response bytes for it to send, or (bytes, body iterator or job, chunked?, close?) for the
        loop to finish: a stream, a response that closes the connection, or a @threaded handler to run."""
        try:
            route = self._dispatch(method, target)
            if route[0] in self._pooled:
                job = _Job()
                job.app, job.route, job.method, job.target, job.ver = self, route, method, target, b"HTTP/1.1"
                job.close, job.head, job.body, job.queued = self._stop_flag[0], head, body, time.monotonic()
                return b"", job, False, False
            status, rbody, ctype, extra = self._run(route, method, head, body)
            if self.access_log:
                self._logbuf.append(b"%s %s %d %d\n" % (method, target, status, len(rbody) if type(rbody) is bytes else 0))
            if type(rbody) is bytes and status >= 200 and status != 204 and status != 304 and not self._stop_flag[0]:
                # _respond() for the common case, written out (Fast never passes HEAD); the loop keeps _date current
                return b"%s\r\nContent-Length: %d%s%s%s" % (
                    _PREFIX.get((status, ctype)) or _prefix(status, ctype), len(rbody), extra, _date[1], rbody)
            res = self._respond(method, b"HTTP/1.1", self._stop_flag[0], status, rbody, ctype, extra)
            return res[0] if res[1] is None and not res[3] else res
        except Exception:  # e.g. a handler returned a malformed response: lose this connection, not the worker
            log.exception("request processing failed")
            return _error(500), None, False, True

    # -- HTTP/1.1 parsing ----------------------------------------------------
    max_body = 10 * 1024 * 1024
    max_header = 16 * 1024
    max_headers = 100
    _queue_timeout = 30.0  # longest a @threaded request may wait for a pool thread; _loop sets it to request_timeout

    def _process(self, st, force_close=False):
        """consume complete requests from st.buf -> (response bytes, close?)"""
        out = []
        buf = st.buf
        while buf:
            if buf[:2] == b"\r\n":  # RFC 9112 2.2: ignore empty lines before a request (whole CRLF pairs only:
                buf = buf[2:]           # a packet may split a pair, and a stray LF must not be eaten)
                continue
            i = buf.find(b"\r\n\r\n")
            if i < 0 or i > self.max_header:
                if i > self.max_header or len(buf) > self.max_header:
                    out.append(_error(431))
                    st.buf = b""
                    return b"".join(out), True
                break
            head = buf[:i]
            le = head.find(b"\r\n")
            parts = (head if le < 0 else head[:le]).split(b" ")
            if len(parts) != 3:
                return self._fail(st, out, 400)
            method, target, ver = parts
            if ver != b"HTTP/1.1" and ver != b"HTTP/1.0":
                return self._fail(st, out, 505 if ver.startswith(b"HTTP/") else 400)
            if not method.isalpha() or not method.isupper() or target[:1] != b"/" or _BAD_TARGET(target):
                return self._fail(st, out, 400)
            nl = head.count(b"\n")
            if nl > self.max_headers:
                return self._fail(st, out, 431)
            if nl != head.count(b"\r\n") or nl != head.count(b"\r") or _BAD_HEADER_LINE(head) or _CTL(head):
                return self._fail(st, out, 400)  # bare CR/LF, folding, "Name :", bad names, NUL: smuggling vectors
            lh = head.lower()
            nhost = lh.count(b"\r\nhost:")
            if nhost > 1 or (nhost == 0 and ver == b"HTTP/1.1"):
                return self._fail(st, out, 400)  # RFC 9112 3.2: exactly one Host header (at most one on 1.0)
            end = i + 4
            body = b""
            close = ver == b"HTTP/1.0" and b"\r\nconnection: keep-alive" not in lh
            if b"\r\nconnection:" in lh and b"close" in lh:
                close = close or bool(re.search(rb"\r\nconnection:[^\r]*\bclose\b", lh))
            te = lh.find(b"\r\ntransfer-encoding:")
            ncl = lh.count(b"\r\ncontent-length:")
            if te >= 0:
                e = lh.find(b"\r\n", te + 2)
                if ncl or lh.count(b"\r\ntransfer-encoding:") > 1:
                    return self._fail(st, out, 400)
                if lh[te + 20:e if e >= 0 else None].strip() != b"chunked":
                    return self._fail(st, out, 501)
                if st.chunk is None:
                    st.chunk = [None, 0, [], 0, 0, 0]  # _dechunk's state, then the framing bytes dropped so far
                try:
                    r = _dechunk(buf, end, self.max_body, st.chunk)
                except OverflowError:
                    return self._fail(st, out, 413)
                except ValueError:
                    return self._fail(st, out, 400)
                if r is None:
                    ch = st.chunk
                    gone = ch[1] - end
                    if gone > 0:  # keep only the head and the unfinished chunk: appending to the whole body on
                        buf = buf[:end] + buf[ch[1]:]  # every read made a chunked upload cost quadratic time
                        ch[0] = ch[1] = end
                        ch[4] = ch[4] and ch[4] - gone
                        ch[5] += gone
                    if ch[5] + len(buf) - end > 2 * self.max_body + 65536:  # framing many times the body: tiny chunks
                        return self._fail(st, out, 413)
                    self._maybe_continue(st, out, lh)
                    st.need = ch[4]  # a chunk of known size: the loop collects the rest in pieces, then calls us
                    break
                st.chunk = None
                body, end = r
            elif ncl:
                if ncl > 1:
                    return self._fail(st, out, 400)
                cl = lh.find(b"\r\ncontent-length:")
                e = lh.find(b"\r\n", cl + 2)
                v = lh[cl + 17:e if e >= 0 else None].strip()
                if not v.isdigit() or len(v) > 12:
                    return self._fail(st, out, 400)
                n = int(v)
                if n > self.max_body:
                    return self._fail(st, out, 413)
                if len(buf) < end + n:
                    self._maybe_continue(st, out, lh)
                    st.need = end + n  # the loop collects the rest in pieces, then calls us once
                    break
                body = buf[end:end + n]
                end += n
            buf = buf[end:]
            st.cont = False
            route = self._dispatch(b"GET" if method == b"HEAD" else method, target)
            if route[0] in self._pooled:  # @threaded: park the connection; a pool thread runs the handler
                job = st.stream = _Job()
                job.app, job.route, job.method, job.target, job.ver = self, route, method, target, ver
                job.close, job.head, job.body, job.queued = close or force_close, head, body, time.monotonic()
                st.buf = buf
                return b"".join(out), False
            status, rbody, ctype, extra = self._run(route, method, head, body)
            close = close or force_close or self._stop_flag[0]  # checked after the handler: shutdown may begin mid-request
            if self.access_log:
                self._logbuf.append(b"%s %s %d %d\n" % (method, target, status, len(rbody) if type(rbody) is bytes else 0))
            if status == 101 and type(rbody) is _WSAccept:  # WebSocket upgrade: from here on the bytes are frames
                out.append(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           b"Sec-WebSocket-Accept: %s%s%s\r\n\r\n" % (
                               rbody.accept, b"\r\nSec-WebSocket-Protocol: " + rbody.protocol.encode() if rbody.protocol else b"",
                               extra))
                st.ws_accept = rbody
                st.buf = buf
                return b"".join(out), False
            data, it, chunked, close = self._respond(method, ver, close, status, rbody, ctype, extra)
            out.append(data)
            if it is not None:
                st.stream, st.chunked = it, chunked
                st.buf = buf
                return b"".join(out), close
            if close:
                st.buf = b""
                return b"".join(out), True
        st.buf = buf
        return b"".join(out), False

    @staticmethod
    def _frame(st, kind, val):
        """frame one pulled stream result; kind 0 = chunk, 1 = end of stream"""
        if kind == 1:
            st.stream = None
            return b"0\r\n\r\n" if st.chunked else b""
        if type(val) is str:
            val = val.encode()
        if not val:
            return b""
        return b"%x\r\n%s\r\n" % (len(val), val) if st.chunked else val

    @staticmethod
    def _pump(st):
        """pull and frame one stream chunk inline (used by app.request(); the server pulls on threads)"""
        job = st.stream
        if type(job) is _Job:
            data, st.stream, st.chunked, _ = job()
            return data
        try:
            return Hayabusa._frame(st, 0, next(st.stream))
        except StopIteration:
            return Hayabusa._frame(st, 1, None)

    @staticmethod
    def _fail(st, out, status):
        out.append(_error(status))
        st.buf, st.chunk = b"", None
        st.linger = True  # the client may still be sending: let it read the error before we close
        return b"".join(out), True

    @staticmethod
    def _maybe_continue(st, out, lh):
        if not st.cont and b"\r\nexpect: 100-continue" in lh:
            out.append(b"HTTP/1.1 100 Continue\r\n\r\n")
            st.cont = True

    # -- testing helper: run a request in process, no socket --------------------
    def request(self, path, method="GET", headers=None, body=b""):
        """run one request in-process -> (status int, headers dict, body bytes)"""
        if isinstance(body, str):
            body = body.encode()
        lines = ["%s %s HTTP/1.1" % (method, path), "Host: test"]
        lines += ["%s: %s" % kv for kv in (headers or {}).items()]
        if body:
            lines.append("Content-Length: %d" % len(body))
        st = _Conn()
        st.buf = ("\r\n".join(lines) + "\r\n\r\n").encode() + body
        raw, _ = self._process(st)
        while st.stream is not None:
            push = st.stream
            if type(push) is Push:  # in-process: what was sent before the handler returned, then the end
                with push._lock:
                    early, push._early = push._early, []
                raw += b"".join(push._frame(d) for d in early if d) + (b"0\r\n\r\n" if push._chunked else b"")
                push._gone()
                break
            raw += self._pump(st)
        h, _, b = raw.partition(b"\r\n\r\n")
        hl = h.decode("latin-1").split("\r\n")
        hdrs = {}
        for line in hl[1:]:
            k, _, v = line.partition(":")
            hdrs[k.strip().lower()] = v.strip()
        return int(hl[0].split(" ")[1]), hdrs, b

    # -- server ------------------------------------------------------------------
    def listen(self, port=None, host=None, workers=None, **opts):
        """serve until SIGTERM/SIGINT. port and host default to the PORT and HOST environment variables,
        then 3000 and 0.0.0.0; workers to WEB_CONCURRENCY, then the usable CPU count. opts: see serve()."""
        serve(self, port=int(port or os.environ.get("PORT") or 3000), host=host or os.environ.get("HOST") or "0.0.0.0",
              workers=workers, **opts)

    def _loop(self, ls, idle_timeout=15.0, request_timeout=30.0, write_timeout=30.0,
              max_conn=None, grace=10.0, stop_event=None, access_log=False, threads=512,
              max_buffered=16 * 1024 * 1024, ws_ping=20.0, ws_max_pending=4 * 1024 * 1024, pubsub=None,
              heartbeat=None, orphaned=None, accept_lock=None, max_queue=512, metrics_interval=0):
        """one worker: serve until told to stop, then drain in-flight requests (up to `grace` seconds).
        max_buffered caps the request-body bytes one worker holds at once (large bodies beyond it get 503),
        and the unsent response bytes (beyond it, readers stalled for a second are dropped, largest first);
        Threaded jobs retain their body budget until collected, even after a disconnect.
        At most threads + max_queue threaded handlers may be outstanding per worker.
        @threaded handlers and stream generators run on a pool of `threads` threads, so code that waits
        there never blocks the loop. heartbeat = (shared array, index, worker_timeout): the loop stamps it
        every second so the master can replace a worker whose loop is stuck; shortly before that, the worker
        prints every thread's stack to stderr to show where it hangs. orphaned() -> True once the master is gone."""
        self._freeze()
        self.access_log = access_log
        self._logbuf = []
        self._queue_timeout = request_timeout
        self._metrics = None
        if metrics_interval:
            self._metrics_lock = threading.Lock()
            self._metrics = dict(handlers_total=0, handler_seconds_total=0.0, handler_5xx_total=0)
        next_report = time.monotonic() + metrics_interval
        dump_after = 0
        if heartbeat:
            heartbeat[0][heartbeat[1]] = time.monotonic()
            if len(heartbeat) > 2 and heartbeat[2]:
                import faulthandler
                try:  # fires only if the loop stops stamping: the stack of a stuck worker, before the master kills it
                    faulthandler.dump_traceback_later(dump_after := max(heartbeat[2] - 2, heartbeat[2] * 0.8))
                except (AttributeError, ValueError, OSError):  # no usable stderr (pythonw, closed fd)
                    dump_after = 0
        max_conn = max_conn or (500 if os.name == "nt" else 10000)  # Windows select() caps near 512 sockets
        stop = self._stop_flag
        if os.name != "nt":
            def on_signal(*_):
                stop[0] = True
            signal.signal(signal.SIGTERM, on_signal)
            signal.signal(signal.SIGINT, on_signal)
        sel = selectors.DefaultSelector()
        accept_box = [accept_lock, 0.0] if accept_lock is not None else None
        ls.setblocking(False)
        sel.register(ls, selectors.EVENT_READ, None)
        R, W = selectors.EVENT_READ, selectors.EVENT_WRITE
        # @threaded handlers and stream pulls run on pool threads; they queue results and poke the loop
        # through a socketpair. A plain queue and threads: concurrent.futures costs several microseconds a job.
        import collections
        import queue
        if orphaned is not None:
            def orphan_guard():  # the loop drains on its own once orphaned; a stuck loop never looks, so end it here
                while not orphaned():
                    time.sleep(1)
                time.sleep(grace + 5)
                os._exit(1)
            threading.Thread(target=orphan_guard, name="hayabusa-orphan-guard", daemon=True).start()
        work = queue.SimpleQueue()
        pool = []  # started as needed, up to `threads`
        busy = 0   # jobs handed to the pool and not yet collected (only the loop thread touches it)

        def pool_thread():
            while True:
                st = work.get()
                if st is None:
                    return
                pull(st)
        done = collections.deque()
        woken = [False]  # a wake byte is on its way: set by the pool threads, cleared by the loop before it empties `done`
        wake_r, wake_w = socket.socketpair()
        wake_r.setblocking(False)
        wake_w.setblocking(False)
        WAKE = object()
        sel.register(wake_r, R, WAKE)
        hub = self._hub = _Hub(sel, wake_w, pubsub, ws_max_pending)
        for p in hub.peers:
            sel.register(p.s, R, p)

        def fire(ws, name, evt):
            fn = ws.events.get(name)
            if fn is not None:
                try:
                    fn(evt, ws)
                except Exception:
                    log.exception("WebSocket %s handler failed", name)
                    if name != "onClose":
                        ws.close(1011, "internal error")

        def ws_fail(st, code, reason):
            """close a WebSocket we refuse to read on: send the close frame, then hang up"""
            ws = st.ws
            ws._close_code = code
            if not ws._close_sent:
                ws._close_sent = True
                hub.write(st, _ws_frame(8, code.to_bytes(2, "big") + reason.encode()[:123]))
                hub.drain()
            ws.readyState = 3
            st.close = True
            if not st.pend:
                hub.dead.append(st)

        def ws_input(st):
            ws = st.ws
            before = len(st.buf)
            try:
                evts = ws._feed(st)
            except _WSError as e:
                ws_fail(st, e.code, e.reason)
                return
            finally:  # a partial frame counts against max_buffered, as an upload does
                held[0] += len(st.buf) - before
            for ev in evts:
                if ev[0] == "close":
                    _, code, reason = ev
                    ws._close_code, ws._close_reason = code, reason
                    if not ws._close_sent:  # echo the close, then hang up
                        ws._close_sent = True
                        hub.write(st, _ws_frame(8, b"" if code == 1005 else code.to_bytes(2, "big")))
                        hub.drain()
                    ws.readyState = 3
                    st.close = True
                    if not st.pend:
                        hub.dead.append(st)
                    return
                if ws.readyState == 1:
                    fire(ws, ev[0], ev[1])

        def pull(st):  # runs on a pool thread; st.stream is touched by no one else meanwhile
            job = st.stream
            try:  # a client that left while this waited in the queue gets no work done for it
                if type(job) is _Job:
                    res = (0, None) if st.dead or not job.claim() else (3, job())
                else:
                    res = (0, None) if st.dead else (0, next(job))
            except StopIteration:
                res = (1, None)
            except BaseException as e:
                res = (2, e)
            done.append((st, res))
            # not `len(done) == 1`: two threads that append at once both see 2, and then nobody ever wakes the loop
            if not woken[0]:  # else an earlier result's wake is pending, and the loop takes every result it finds
                woken[0] = True
                try:
                    wake_w.send(b"\0")
                except OSError:  # buffer full: the loop is already due to wake
                    pass

        def start_pull(st):
            st.pulling = True
            try:
                sel.unregister(st.s)  # nothing to send until the chunk arrives; pipelined input waits in the kernel
            except (KeyError, ValueError):
                pass
            jobs.append(st)
        jobs = []  # handed to the pool once per loop turn, just before the loop sleeps: waking a pool thread
        conns = set()  # while the loop still has work makes the two fight over the interpreter lock
        process = self._process
        fast = _Fast(self._fast, int(self.max_header), int(self.max_headers), int(self.max_body)) if _Fast is not None else None
        stopping = False
        accepting = True  # False while out of file descriptors
        deadline = 0.0
        next_sweep = time.monotonic() + 1

        # request bytes all connections hold now: kept as they change, and recounted exactly every second
        held = [0]

        # Admission happens before sending earlier pipelined replies. Keep reservations
        # separate from conns: a disconnected job can still be running or in work.
        outstanding = job_bytes = rejected = 0

        def overload():
            nonlocal rejected
            rejected += 1
            return _error(503)

        def admit(job):
            nonlocal outstanding, job_bytes
            n = len(job.body)
            if outstanding >= threads + max_queue or (n and held[0] + n > max_buffered):
                return False
            outstanding += 1
            job_bytes += n
            held[0] += n
            return True

        def release(job):
            nonlocal outstanding, job_bytes, rejected
            rejected += job.expired
            outstanding -= 1
            job_bytes -= len(job.body)
            held[0] -= len(job.body)
            job.body = b""

        def cost(st):  # (decoded chunks of an unfinished chunked body are held too)
            return (st.size if st.parts else len(st.buf)) + (st.chunk[3] if st.chunk else 0)

        def linger_close(st, data=b""):
            """send a final reply, stop writing, and read-and-discard input for up to 2 s before closing.
            Closing while the client is still uploading would reset the connection and lose the reply."""
            held[0] -= cost(st)
            try:
                if data:
                    st.s.send(data)
                st.s.shutdown(socket.SHUT_WR)
            except OSError:
                st.parts, st.buf, st.chunk = [], b"", None  # already subtracted above
                drop(st)
                return
            st.parts, st.need, st.size, st.buf, st.pend, st.chunk = [], 0, 0, b"", b"", None
            st.linger, st.last = True, now
            if st.stream is None:
                try:
                    sel.modify(st.s, R, st)
                except (KeyError, ValueError):
                    sel.register(st.s, R, st)

        def drop(st):
            if st in conns:
                held[0] -= cost(st)
            conns.discard(st)
            if st.push is not None:
                st.push._gone()
            st.parts, st.need, st.size, st.chunk = [], 0, 0, None
            ws = st.ws
            if ws is not None and not getattr(ws, "_gone", False):
                ws._gone = True
                for t in tuple(ws.topics):
                    ws.unsubscribe(t)
                ws.readyState = 3
                fire(ws, "onClose", WSEvent(code=ws._close_code, reason=ws._close_reason))
            if st.pulling:
                st.dead = True  # generator is running on a thread; close it when its pull returns
            elif st.stream is not None:
                if type(st.stream) is _Job:  # disconnected before an earlier reply finished writing
                    release(st.stream)
                _end_stream(st.stream)
                st.stream = None
            try:
                sel.unregister(st.s)
            except (KeyError, ValueError, OSError):
                pass
            try:
                st.s.close()
            except OSError:
                pass

        while True:
            if not stopping and (stop[0] or (stop_event is not None and stop_event.is_set())):
                stopping = stop[0] = True
                deadline = time.monotonic() + grace
                if accepting:
                    sel.unregister(ls)
                ls.close()
                for st in tuple(conns):
                    if st.ws is not None:
                        st.ws.close(1001, "server shutting down")  # clients reply, or `grace` ends it
                    elif not st.buf and not st.pend and st.stream is None:  # idle; in-flight streams get `grace`
                        drop(st)
            if stopping and (not conns or time.monotonic() > deadline):
                for st in tuple(conns):
                    drop(st)
                for _ in pool:
                    work.put(None)
                self._flush_log()
                if dump_after:
                    faulthandler.cancel_dump_traceback_later()
                return
            if jobs:
                for st in jobs:
                    work.put(st)
                busy += len(jobs)
                jobs.clear()
                while len(pool) < min(busy, threads):
                    t = threading.Thread(target=pool_thread, name="hayabusa-%d" % len(pool), daemon=True)
                    try:
                        t.start()
                    except RuntimeError:  # out of memory or a thread limit (small box, ulimit -u, pids cgroup)
                        log.warning("cannot start pool thread %d; this worker keeps %d threads", len(pool) + 1, len(pool))
                        threads = max(len(pool), 1)  # (with none, the next turn tries again)
                        break
                    pool.append(t)
            if hub.batch:
                hub.drain()
            events = sel.select(0.25 if stopping else 1.0)
            now = time.monotonic()
            _date_hdr()  # once per wakeup: the fast path reads _date[1] as it is
            for key, ev in events:
                st = key.data
                if type(st) is _Peer:
                    if ev & W:
                        hub.flush(st)
                    if ev & R:
                        hub.receive(st)
                    continue
                if st is WAKE:
                    try:
                        while wake_r.recv(4096):
                            pass
                    except OSError:
                        pass
                    woken[0] = False  # after the bytes are read and before `done` is: a result added from here on wakes us again
                    while hub.outq:  # sends, publishes and subscriptions requested from other threads
                        fn, args = hub.outq.popleft()
                        try:
                            fn(*args)
                        except Exception:
                            log.error("WebSocket call from another thread failed", exc_info=True)
                    while done:
                        st, (kind, val) = done.popleft()
                        busy -= 1
                        st.pulling = False
                        if type(st.stream) is _Job:
                            release(st.stream)
                        if st.dead:  # the client left while a thread was busy for it
                            _end_stream(val[1] if kind == 3 else st.stream if kind == 0 else None)
                            st.stream = None
                            continue
                        if kind == 2:
                            log.error("threaded handler or stream generator failed", exc_info=val)
                            st.stream = None
                            drop(st)  # status already sent: closing is the only honest signal left
                            continue
                        if kind == 3:  # a @threaded handler returned
                            st.pend, st.stream, st.chunked, close = val
                            st.close = st.close or close
                        else:
                            st.pend = self._frame(st, kind, val)
                        st.last = now
                        try:  # send at once: most responses fit, which saves a trip through the selector
                            n = st.s.send(st.pend)
                        except (BlockingIOError, InterruptedError):
                            n = 0
                        except OSError:
                            drop(st)
                            continue
                        if n == len(st.pend) and st.stream is None and not st.close and not st.buf and not stopping:
                            st.pend = b""
                            sel.register(st.s, R, st)
                        else:  # the write branch finishes it: the rest of the bytes, the stream, the close
                            st.pend = memoryview(st.pend)[n:]  # a view: no copy of a large response
                            sel.register(st.s, W, st)
                    continue
                if st is None:
                    while True:
                        try:
                            s = _accept(ls, accept_box)
                        except OSError as e:  # BlockingIOError: another worker took it
                            if e.errno in (errno.EMFILE, errno.ENFILE, errno.ENOBUFS, errno.ENOMEM):
                                # out of descriptors: the backlog stays readable, so select() would spin.
                                # Stop accepting until the next sweep; connections wait in the kernel queue
                                log.error("cannot accept connections: %s", e.strerror)
                                sel.unregister(ls)
                                accepting = False
                            break
                        if s is None:
                            break
                        if len(conns) >= max_conn:
                            s.close()
                            continue
                        s.setblocking(False)
                        try:
                            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except OSError:
                            pass
                        st = _Conn()
                        st.s, st.fd, st.last = s, s.fileno(), now
                        conns.add(st)
                        sel.register(s, R, st)
                    continue
                s = st.s
                before = cost(st)
                if ev & W:
                    try:
                        n = s.send(st.pend)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        drop(st)
                        continue
                    st.last = now
                    if n < len(st.pend):
                        if type(st.pend) is bytearray:  # a WebSocket / Push queue: drop the sent bytes in place
                            del st.pend[:n]
                        else:
                            st.pend = st.pend[n:]
                        continue
                    st.pend = b""
                    if type(st.stream) is Push:  # its head is out: pieces go straight to the connection from now on
                        st.push, st.stream = st.stream, None
                        st.push._attach(st, hub)
                    if st.push is not None:
                        if st.push._done:  # ended, and everything is sent
                            drop(st)
                        else:
                            sel.modify(s, R, st)  # reading only to notice that the client left
                        continue
                    if st.ws is not None:
                        if st.close:
                            drop(st)
                        else:
                            sel.modify(s, R, st)
                        continue
                    if st.stream is not None:
                        start_pull(st)
                        continue
                    if st.close:
                        if st.linger:
                            linger_close(st)
                        else:
                            drop(st)
                        continue
                    sel.modify(s, R, st)
                    if not st.buf:
                        if stopping:
                            drop(st)
                        continue
                else:
                    try:  # an idle plain-HTTP connection may take the fast path, which reads for itself
                        data = (fast(st.fd) if fast is not None and not st.buf and st.ws is None and st.push is None
                                and not st.linger else s.recv(65536))
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        drop(st)
                        continue
                    if data is None:  # the fast path answered the request
                        st.last = now
                        continue
                    if type(data) is tuple:  # the fast path ran the handler; the response is ours to send
                        st.pend, st.stream, st.chunked, st.close = data
                        if type(st.stream) is _Job and not admit(st.stream):
                            st.stream, st.close = None, True
                            linger_close(st, overload())
                            continue
                        st.last = now
                        if st.pend:
                            sel.modify(s, W, st)
                        else:  # a @threaded handler: nothing to send before it has run
                            start_pull(st)
                        continue
                    if not data:
                        drop(st)
                        continue
                    if st.linger and st.close:
                        continue  # discarding the rest of a rejected upload
                    if st.push is not None:
                        continue  # a client has nothing to say during a push response
                    if st.ws is not None:
                        st.buf += data
                        held[0] += len(data)
                        st.ws._rx, st.ws._ping_sent = now, 0.0
                        if held[0] > max_buffered and len(st.buf) > 65536 and st.ws.readyState == 1:
                            ws_fail(st, 1013, "server busy")  # partial messages past this worker's memory budget
                            continue
                        ws_input(st)
                        continue
                    if not st.buf:
                        st.t0 = now
                    if st.need:  # large body in progress: collect pieces (no quadratic re-copying)
                        if not st.parts:
                            st.size = len(st.buf)
                        st.parts.append(data)
                        st.size += len(data)
                        st.last = now
                        held[0] += cost(st) - before
                        before = cost(st)
                        if st.size < st.need and st.size > self.max_header and held[0] > max_buffered:
                            st.close = True  # this worker holds too many request bodies: shed load, don't get OOM-killed
                            linger_close(st, overload())
                            continue
                        if st.size < st.need:
                            continue
                        st.buf = b"".join([st.buf] + st.parts)  # one copy
                        st.parts, st.need, st.size = [], 0, 0
                    else:
                        st.buf += data
                st.last = now
                try:
                    out, st.close = process(st, stopping)
                    held[0] += cost(st) - before
                except Exception:  # e.g. a handler returned a malformed response: lose this connection, not the worker
                    log.exception("request processing failed")
                    try:
                        s.send(_error(500))
                    except OSError:
                        pass
                    drop(st)
                    continue
                if type(st.stream) is _Job and not admit(st.stream):
                    st.stream, st.close, st.linger = None, True, True
                    out += overload()
                if st.ws_accept is not None:  # upgraded: send the 101, open the socket, read any early frames
                    st.ws = WebSocket(st, hub, st.ws_accept)
                    st.ws_accept = None
                    st.ws._rx = now
                    st.close = False
                    hub.write(st, out)
                    fire(st.ws, "onOpen", WSEvent())
                    if st.buf and st.ws.readyState == 1:
                        ws_input(st)
                    continue
                if st.need > 1024 * 1024 and sum(c.need for c in conns) > max_buffered:
                    st.close = True  # declared bodies would exceed this worker's memory budget: refuse before reading
                    linger_close(st, out + overload())
                    continue
                if (not st.close and st.stream is None and cost(st) > self.max_header
                        and held[0] > max_buffered):  # incomplete requests, chunked ones too, past the budget
                    st.close = True
                    linger_close(st, out + overload())
                    continue
                if out:
                    try:
                        n = s.send(out)
                    except (BlockingIOError, InterruptedError):
                        n = 0
                    except OSError:
                        drop(st)
                        continue
                    if n < len(out) or st.stream is not None:
                        st.pend = memoryview(out)[n:]
                        sel.modify(s, W, st)
                        continue
                elif st.stream is not None:  # a @threaded handler with nothing to flush before it
                    start_pull(st)
                    continue
                if st.close and st.linger:
                    linger_close(st)
                elif st.close or (stopping and not st.buf):
                    drop(st)
                elif st.buf and not out:
                    pass  # partial request: keep its start time for the request timeout
                elif st.buf:
                    st.t0 = now  # pipelined leftovers start a new request
            if hub.dead:
                for st in hub.dead:
                    drop(st)
                hub.dead.clear()
            if now >= next_sweep:
                next_sweep = now + 1
                held[0] = job_bytes + sum(cost(c) for c in conns)
                for st in tuple(conns):
                    ws = st.ws
                    if ws is not None:
                        if st.pend and now - st.last > write_timeout:
                            drop(st)
                        elif ws.readyState == 2 and now - ws._closing_since > 5:
                            drop(st)  # we said goodbye; the client never answered
                        elif ws.readyState == 1 and any(t and now - t > request_timeout
                                                         for t in (ws._frame_since, ws._msg_since)):
                            ws_fail(st, 1008, "message took too long")  # a trickle kept it "alive" and held its buffer
                        elif ws._ping_sent and now - ws._ping_sent > ws_ping:
                            drop(st)  # no pong, no data: the connection is dead
                        elif not ws._ping_sent and now - ws._rx > ws_ping:
                            ws._ping_sent = now
                            hub.write(st, _ws_frame(9, b""))
                    elif st.push is not None:  # idle by nature: it ends when the app or the client ends it
                        if st.pend and now - st.last > write_timeout:
                            drop(st)
                    elif st.linger and st.close:
                        if now - st.last > 2:
                            drop(st)
                    elif st.pend:
                        if now - st.last > write_timeout:
                            drop(st)
                    elif st.stream is not None:  # waiting on the generator: it sets the pace (server-sent events may idle)
                        job = st.stream
                        if st.pulling and type(job) is _Job and now - job.queued > request_timeout and job.claim():
                            # every pool thread is busy (perhaps stuck): answer instead of letting the request wait
                            try:
                                st.s.send(overload())
                            except OSError:
                                pass
                            drop(st)  # its queue entry is skipped when a thread reaches it
                        elif st.pulling and now - st.last > idle_timeout and _peer_closed(st.s):
                            drop(st)  # the client left: free its socket even if the generator or handler never returns
                    elif st.buf:
                        if now - st.t0 > request_timeout:
                            try:
                                st.s.send(_error(408))
                            except OSError:
                                pass
                            drop(st)
                    elif now - st.last > idle_timeout:
                        drop(st)
                if not accepting and not stopping:
                    sel.register(ls, R, None)
                    accepting = True
                unsent = sum(len(c.pend) for c in conns if c.ws is None and c.push is None)  # those have their own cap
                if unsent > max_buffered:  # responses waiting for slow readers: drop the most stalled, largest first
                    for st in sorted((c for c in conns if c.ws is None and c.push is None and c.pend and now - c.last > 1),
                                     key=lambda c: len(c.pend), reverse=True):
                        if unsent <= max_buffered:
                            break
                        unsent -= len(st.pend)
                        drop(st)
                stats = dict(pid=os.getpid(), connections=len(conns), websockets=sum(c.ws is not None for c in conns),
                             pool_threads=len(pool), pool_queue=work.qsize(), threaded_outstanding=outstanding,
                             overload_503_total=rejected, threaded_body_bytes=job_bytes, buffered_bytes=held[0],
                             pending_http_bytes=unsent)
                if self._metrics is not None:
                    with self._metrics_lock:
                        stats.update(self._metrics)
                    if now >= next_report:
                        log.info("worker metrics %s", _jsonlib.dumps(stats))
                        next_report = now + metrics_interval
                self._worker_stats = stats
                self._flush_log()
                if heartbeat:
                    heartbeat[0][heartbeat[1]] = now
                    if dump_after:
                        faulthandler.dump_traceback_later(dump_after)  # re-arming cancels the previous timer
                if orphaned is not None and orphaned():  # the master died without stopping us: don't serve on
                    stop[0] = True

    def _flush_log(self):
        if self._logbuf:
            lines, self._logbuf = self._logbuf, []  # swap: pool threads may append at any moment
            try:
                sys.stdout.buffer.write(b"".join(lines))
                sys.stdout.flush()
            except OSError:
                pass


# ===================================================================================================
# WebSockets (RFC 6455) and pub/sub
# ===================================================================================================
_WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_WS_CLOSE_OK = set(range(1000, 1004)) | set(range(1007, 1012)) | set(range(3000, 5000))


class WSEvent:
    """onMessage: evt.data (str for text, bytes for binary); onClose: evt.code, evt.reason; onError: evt.error"""
    __slots__ = ("data", "code", "reason", "error")

    def __init__(self, data=None, code=None, reason="", error=None):
        self.data, self.code, self.reason, self.error = data, code, reason, error


class _WSAccept:
    __slots__ = ("events", "accept", "protocol", "max_message")

    def __init__(self, events, accept, protocol, max_message):
        self.events, self.accept, self.protocol, self.max_message = events, accept, protocol, max_message


def upgradeWebSocket(factory=None, *, origins=None, protocols=None, max_message=1 << 20):
    """app.get("/ws/:room", upgradeWebSocket(lambda c: {"onOpen": ..., "onMessage": ..., "onClose": ...}))
    Callbacks get (event, ws) and run on the event loop: keep them quick; do slow work on a thread and call
    ws.send() from there (thread-safe).
    origins: None = browsers must be same-origin (blocks cross-site WebSocket hijacking); a list of allowed
    origins such as ["https://app.example.com"]; or "*" to allow any (only for public, cookie-less endpoints)."""
    if isinstance(origins, str) and origins != "*":
        origins = [origins]  # "x" in "https://x.example" would be a substring test

    def wrap(make):
        def handler(c):
            h = c.req.header
            if c.req.method != "GET":
                raise HTTPException(405)
            if "websocket" not in (h("upgrade") or "").lower() or "upgrade" not in (h("connection") or "").lower():
                return c.text("expected a WebSocket upgrade", 426, headers={"Upgrade": "websocket"})
            if (h("sec-websocket-version") or "").strip() != "13":
                return c.text("unsupported WebSocket version", 426, headers={"Sec-WebSocket-Version": "13"})
            key = (h("sec-websocket-key") or "").strip()
            try:
                raw = __import__("base64").b64decode(key, validate=True)
            except ValueError:
                raw = b""
            if len(raw) != 16:
                raise HTTPException(400, "bad Sec-WebSocket-Key")
            origin = h("origin")
            if origin is not None and origins != "*":
                if origins is None:
                    from urllib.parse import urlsplit
                    ok = urlsplit(origin).netloc.lower() == (h("host") or "").lower()
                else:
                    ok = origin in origins
                if not ok:
                    raise HTTPException(403, "origin not allowed")
            offered = [p.strip() for p in (h("sec-websocket-protocol") or "").split(",") if p.strip()]
            proto = next((p for p in offered if p in protocols), None) if protocols else None
            import hashlib, base64
            acc = base64.b64encode(hashlib.sha1(key.encode() + _WS_GUID).digest())
            return (101, _WSAccept(make(c) or {}, acc, proto, max_message), None)
        return handler
    return wrap(factory) if factory is not None else wrap


def _ws_frame(op, payload):
    n = len(payload)
    if n < 126:
        return bytes((0x80 | op, n)) + payload
    if n < 65536:
        return bytes((0x80 | op, 126)) + n.to_bytes(2, "big") + payload
    return bytes((0x80 | op, 127)) + n.to_bytes(8, "big") + payload


def _unmask(mask, data):
    if _unmask_native is not None:
        return _unmask_native(mask, data)
    return _unmask_py(mask, data)


def _unmask_py(mask, data):  # what the Rust core's unmask() does; tests keep the two equal
    if not data:
        return data
    n = len(data)  # XOR as one big integer: ~100x faster than a Python byte loop
    m = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(m, "little")).to_bytes(n, "little")


class _WSError(Exception):
    def __init__(self, code, reason):
        self.code, self.reason = code, reason


class WebSocket:
    """the `ws` passed to callbacks: send(), close(), subscribe(), unsubscribe(), publish(); `data` is yours"""

    def __init__(self, st, hub, acc):
        self._st, self._hub = st, hub
        self.events = acc.events
        self.protocol = acc.protocol
        self.max_message = acc.max_message
        self.data = {}
        self.topics = set()
        self.readyState = 1  # 1 open, 2 closing, 3 closed
        self._frag, self._fragop = [], 0
        self._fragsize = 0
        self._close_code, self._close_reason = 1006, ""
        self._close_sent = False
        self._ping_sent = 0.0
        self._frame_since = self._msg_since = 0.0  # when the frame / fragmented message still arriving began

    def send(self, data):
        if self.readyState != 1:
            return False
        if isinstance(data, str):
            frame = _ws_frame(1, data.encode())
        else:
            frame = _ws_frame(2, bytes(data))
        self._hub.write(self._st, frame)
        return True

    def close(self, code=1000, reason=""):
        if self._hub.later(self.close, code, reason) or self.readyState != 1:
            return
        self.readyState = 2
        self._close_sent = True
        self._closing_since = time.monotonic()
        reason = reason.encode()[:123].decode("utf-8", "ignore").encode()  # not cut inside a character
        self._hub.write(self._st, _ws_frame(8, code.to_bytes(2, "big") + reason))

    def subscribe(self, topic):
        if self._hub.later(self.subscribe, topic) or self.readyState == 3:
            return
        self.topics.add(topic)
        self._hub.topics.setdefault(topic, set()).add(self)

    def unsubscribe(self, topic):
        if self._hub.later(self.unsubscribe, topic):
            return
        self.topics.discard(topic)
        subs = self._hub.topics.get(topic)
        if subs is not None:
            subs.discard(self)
            if not subs:
                del self._hub.topics[topic]

    def publish(self, topic, data):
        """send to every subscriber of topic in every worker, except this socket"""
        self._hub.publish(topic, data, exclude=self)

    # -- incoming frames (event loop) --
    def _feed(self, st):
        """parse complete frames from st.buf -> list of (callback name, WSEvent)"""
        buf, p, out = st.buf, 0, []
        n = len(buf)
        while n - p >= 2:
            b0, b1 = buf[p], buf[p + 1]
            if b0 & 0x70:
                raise _WSError(1002, "reserved bits set (no extensions negotiated)")
            if not b1 & 0x80:
                raise _WSError(1002, "client frames must be masked")
            op, fin, ln, h = b0 & 0x0F, b0 & 0x80, b1 & 0x7F, 2
            if ln == 126:
                if n - p < 4:
                    break
                ln, h = int.from_bytes(buf[p + 2:p + 4], "big"), 4
            elif ln == 127:
                if n - p < 10:
                    break
                ln, h = int.from_bytes(buf[p + 2:p + 10], "big"), 10
                if ln >> 63:
                    raise _WSError(1002, "bad length")
            if op >= 8 and (not fin or ln > 125):
                raise _WSError(1002, "bad control frame")
            if op < 8 and self._fragsize + ln > self.max_message:
                raise _WSError(1009, "message too big")
            if n - p < h + 4 + ln:
                break
            payload = _unmask(buf[p + h:p + h + 4], buf[p + h + 4:p + h + 4 + ln])
            p += h + 4 + ln
            if op == 0:
                if not self._fragop:
                    raise _WSError(1002, "continuation without a start frame")
                if len(self._frag) >= 1024:  # each piece costs memory even when empty, which max_message does not see
                    raise _WSError(1009, "message in too many fragments")
                self._frag.append(payload)
                self._fragsize += ln
                if fin:
                    out.append(self._message(self._fragop, b"".join(self._frag)))
                    self._frag, self._fragop, self._fragsize = [], 0, 0
            elif op in (1, 2):
                if self._fragop:
                    raise _WSError(1002, "new message before the previous one finished")
                if fin:
                    out.append(self._message(op, payload))
                else:
                    self._frag, self._fragop, self._fragsize = [payload], op, ln
            elif op == 8:
                code, reason = 1005, ""
                if len(payload) == 1:
                    raise _WSError(1002, "bad close frame")
                if payload:
                    code = int.from_bytes(payload[:2], "big")
                    if code not in _WS_CLOSE_OK:
                        raise _WSError(1002, "bad close code")
                    try:
                        reason = payload[2:].decode()
                    except UnicodeDecodeError:
                        raise _WSError(1007, "close reason is not UTF-8") from None
                out.append(("close", code, reason))
                break  # nothing after a close frame counts
            elif op == 9:
                self._hub.write(st, _ws_frame(10, payload))
            elif op == 10:
                pass
            else:
                raise _WSError(1002, "unknown opcode")
        st.buf = buf[p:] if p else buf
        now = time.monotonic()  # (the loop's sweep closes what has been arriving for longer than request_timeout)
        if not st.buf:
            self._frame_since = 0.0
        elif p or not self._frame_since:  # a frame completed: the bytes left are the start of the next
            self._frame_since = now
        if not self._fragop:
            self._msg_since = 0.0
        elif not self._msg_since:
            self._msg_since = now
        return out

    @staticmethod
    def _message(op, payload):
        if op == 1:
            try:
                return ("onMessage", WSEvent(payload.decode()))
            except UnicodeDecodeError:
                raise _WSError(1007, "text message is not UTF-8") from None
        return ("onMessage", WSEvent(payload))


class _Peer:
    """a channel to one other worker: messages out (queued when the peer is busy) and in"""
    __slots__ = ("s", "out", "outsize", "inbuf")

    def __init__(self, s):
        self.s, self.out, self.outsize, self.inbuf = s, __import__("collections").deque(), 0, b""


class _Hub:
    """per-worker WebSocket state: topic subscriptions, output queue for other threads, relay to other workers"""
    RELAY_MAX = 200 * 1024          # largest message published across workers: one datagram fits a stock socket buffer
    RELAY_QUEUE_MAX = 64 << 20      # per peer; beyond this the peer is hopelessly behind and messages are dropped

    def __init__(self, sel, wake_w, pubsub, max_pending):
        self.sel, self.wake_w = sel, wake_w
        self.topics = {}
        self.outq = __import__("collections").deque()
        self.batch = {}  # connection -> frames written in this loop turn
        self.tid = __import__("threading").get_ident()
        self.dead = []
        self.max_pending = max_pending
        self.peers = []
        self.seq = False
        self.relay_dropped = 0
        if pubsub:
            socks, self.seq = pubsub
            for x in socks:
                x.setblocking(False)
                self.peers.append(_Peer(x))

    def later(self, fn, *args):
        """called from another thread: have the loop run fn(*args) and return True. On the loop thread: False.
        Sockets and subscriptions belong to the loop thread, so other threads change them only this way."""
        if __import__("threading").get_ident() == self.tid:
            return False
        self.outq.append((fn, args))
        try:
            self.wake_w.send(b"\0")
        except OSError:
            pass
        return True

    def write(self, st, data):
        if __import__("threading").get_ident() != self.tid:  # checked here too: no extra call on the loop's hot path
            self.later(self.write, st, data)
            return
        # Frames wait for the end of the loop turn (drain()): a broadcast that reaches one connection
        # many times in a turn then costs one send() for it, not one for each message.
        frames = self.batch.get(st)
        if frames is None:
            self.batch[st] = [data]
        else:
            frames.append(data)

    def drain(self):
        """send what this loop turn wrote; the loop calls it before it sleeps"""
        batch, self.batch = self.batch, {}
        for st, frames in batch.items():
            self._write(st, frames[0] if len(frames) == 1 else b"".join(frames))

    def _write(self, st, data):
        if st.s is None or st in self.dead:
            return
        if not st.pend:
            try:
                n = st.s.send(data)
            except (BlockingIOError, InterruptedError):
                n = 0
            except OSError:
                self.dead.append(st)
                return
            if n == len(data):
                return
            st.pend = bytearray(memoryview(data)[n:])  # a bytearray: later frames append without copying it all
            try:
                self.sel.modify(st.s, selectors.EVENT_READ | selectors.EVENT_WRITE, st)
            except (KeyError, ValueError):
                pass
        else:
            if type(st.pend) is not bytearray:  # the rest of an HTTP response (bytes or a memoryview)
                st.pend = bytearray(st.pend)
            st.pend += data  # in place: a slow reader near the cap cost a 4 MB copy per frame
            if len(st.pend) > self.max_pending:  # client not reading: drop it rather than buffer without limit
                self.dead.append(st)

    def publish(self, topic, data, exclude=None, relay=True):
        binary = not isinstance(data, str)
        payload = bytes(data) if binary else data.encode()
        t = topic.encode()
        # refused here, in the caller's thread: raised later on the loop it would take the worker down
        if len(t) > 65535:  # its length travels in 2 bytes
            raise ValueError("topic longer than 65535 bytes")
        if relay and self.peers and 3 + len(t) + len(payload) > self.RELAY_MAX:
            raise ValueError("published message too large to relay between workers (max %d KB)" % (self.RELAY_MAX >> 10))
        if self.later(self.publish, topic, data, exclude):
            return
        frame = _ws_frame(2 if binary else 1, payload)
        for ws in tuple(self.topics.get(topic, ())):
            if ws is not exclude and ws.readyState == 1:
                self.write(ws._st, frame)
        if relay and self.peers:
            msg = bytes((binary,)) + len(t).to_bytes(2, "big") + t + payload
            if not self.seq:
                msg = len(msg).to_bytes(4, "big") + msg  # stream channel: length-prefix framing
            for p in self.peers:
                self._send(p, msg)

    def _send(self, p, msg):
        if p.out:  # keep order: queue behind what is already waiting
            if p.outsize + len(msg) > self.RELAY_QUEUE_MAX:
                self.relay_dropped += 1
                if self.relay_dropped % 1000 == 1:
                    log.error("pub/sub relay to a worker is %d MB behind: dropped %d messages",
                              p.outsize >> 20, self.relay_dropped)
                return
            p.out.append(msg)
            p.outsize += len(msg)
            return
        try:
            n = p.s.send(msg)
        except (BlockingIOError, InterruptedError):
            n = 0
        except OSError as e:
            if e.errno == errno.EMSGSIZE:  # larger than the channel takes: say so instead of losing it silently
                log.error("pub/sub message of %d bytes is too large for the relay between workers", len(msg))
            return  # peer gone (restarting); it re-reads its socket when back
        if n < len(msg):  # SOCK_SEQPACKET sends whole messages or nothing; a stream may send part
            p.out.append(msg[n:] if (n and not self.seq) else msg)
            p.outsize += len(msg) - n
            self.sel.modify(p.s, selectors.EVENT_READ | selectors.EVENT_WRITE, p)

    def flush(self, p):
        while p.out:
            msg = p.out[0]
            try:
                n = p.s.send(msg)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                p.out.clear()
                p.outsize = 0
                break
            if n < len(msg):
                if not self.seq:
                    p.out[0] = msg[n:]
                    p.outsize -= n
                return
            p.out.popleft()
            p.outsize -= n
        self.sel.modify(p.s, selectors.EVENT_READ, p)

    def receive(self, p):
        while True:
            try:
                d = p.s.recv(self.RELAY_MAX + 8 if self.seq else 262144)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            if not d:  # every holder of the other end is gone (the master too): stop watching, or select() spins
                self.peers.remove(p)
                self.sel.unregister(p.s)
                return
            if self.seq:
                self._deliver(p, d)
                continue
            buf = p.inbuf + d
            i = 0
            while len(buf) - i >= 4:
                n = int.from_bytes(buf[i:i + 4], "big")
                if len(buf) - i - 4 < n:
                    break
                self._deliver(p, buf[i + 4:i + 4 + n])
                i += 4 + n
            p.inbuf = buf[i:]

    def _deliver(self, source, msg):
        # A tree has exactly one path between workers. Forward the original
        # bytes to the other branches, preserving order without echoing.
        if len(self.peers) > 1:
            frame = msg if self.seq else len(msg).to_bytes(4, "big") + msg
            for peer in self.peers:
                if peer is not source:
                    self._send(peer, frame)
        binary = msg[0]
        tl = int.from_bytes(msg[1:3], "big")
        topic = msg[3:3 + tl].decode("utf-8", "replace")
        payload = msg[3 + tl:]
        self.publish(topic, payload if binary else payload.decode("utf-8", "replace"), relay=False)


class _Conn:
    __slots__ = ("s", "fd", "buf", "pend", "close", "last", "t0", "cont", "stream", "chunked", "pulling", "dead",
                 "need", "parts", "size", "linger", "ws", "ws_accept", "chunk", "push")

    def __init__(self):
        self.s = None
        self.fd = -1
        self.buf = b""
        self.pend = b""
        self.close = False
        self.last = self.t0 = 0.0
        self.cont = False
        self.stream = None
        self.chunked = False
        self.pulling = False
        self.dead = False
        self.need = 0     # bytes a pending Content-Length request needs in total (0 = unknown)
        self.parts = []   # body pieces received since `need` was set
        self.size = 0     # len(buf) + bytes in parts
        self.linger = False  # closing after an error: discard input briefly so the client sees the reply
        self.ws = None         # WebSocket once upgraded
        self.ws_accept = None  # set by _process when a handler accepted an upgrade
        self.chunk = None      # where decoding an incomplete chunked body stopped (see _dechunk)
        self.push = None       # the Push this connection's response is, once its head is out


def _accept(ls, lock=None):
    """-> a new connection from the listening socket, or None when there is none to take now.
    lock: [a multiprocessing Lock, monotonic time until which to skip it] for spawned workers (Windows), where
    accept() on the shared socket was seen to block although the socket is non-blocking, after another worker
    took the connection first. Under the lock no other worker can take it between the readiness check and the
    accept. Busy for 0.5 s: its holder died holding it (or was paused that long), so skip it for a minute."""
    if lock is None or time.monotonic() < lock[1]:
        return ls.accept()[0]
    if not lock[0].acquire(timeout=0.5):  # held only around one accept
        log.error("the accept lock stayed busy for 0.5 s: accepting without it for a minute")
        lock[1] = time.monotonic() + 60
        return ls.accept()[0]
    try:
        return ls.accept()[0] if select.select([ls], [], [], 0)[0] else None
    finally:
        lock[0].release()


def _peer_closed(s):
    """True once the client has closed or reset its end (a socket we are not reading from)"""
    try:
        return s.recv(1, socket.MSG_PEEK) == b""
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return True


def _dechunk(buf, p, limit, state=None):
    """decode a chunked body starting at p -> (body, end offset), or None if incomplete.
    state: a list kept for one request between calls; an incomplete body resumes where the last call stopped
    instead of being parsed again from the start (which made many tiny chunks cost quadratic time)."""
    body_start = p
    if state and state[0] == p:
        _, p, parts, total = state[:4]
    else:
        parts, total = [], 0

    def wait(at, need=0):  # incomplete: remember the complete chunks so far, where the next one starts, and
        if state is not None:  # the buffer length that completes it (0: its size line is not complete yet)
            state[:5] = [body_start, at, parts, total, need]  # [:5]: entries after these belong to the caller
        return None
    while True:
        start = p
        e = buf.find(b"\r\n", p)
        if e < 0:
            if len(buf) - p > 1024:
                raise ValueError("chunk size line too long")
            return wait(start)
        line = buf[p:e]
        if b"\n" in line or b"\r" in line or _CTL(line):
            raise ValueError("bad chunk size line")
        size, semi, _ = line.partition(b";")
        if semi:
            size = size.rstrip(b" \t")  # BWS before a chunk extension is allowed
        if not _HEX(size):
            raise ValueError("bad chunk size")
        n = int(size, 16)
        p = e + 2
        if n == 0:
            while True:  # optional trailer fields, then an empty line
                if p - start > 8192:  # trailers are re-parsed on every read: cap them all, not each line
                    raise ValueError("trailers too long")
                e = buf.find(b"\r\n", p)
                if e < 0:
                    if len(buf) - start > 8192:
                        raise ValueError("trailers too long")
                    return wait(start)
                if e == p:
                    return b"".join(parts), e + 2
                field = buf[p:e]
                if (_BAD_HEADER_LINE(b"\r\n" + field) or b"\n" in field or b"\r" in field or _CTL(field)
                        or field.split(b":", 1)[0].lower() in (b"content-length", b"transfer-encoding", b"host")):
                    raise ValueError("bad trailer field")
                p = e + 2
        if total + n > limit:
            raise OverflowError
        if len(buf) < p + n + 2:
            return wait(start, p + n + 2)
        if buf[p + n:p + n + 2] != b"\r\n":
            raise ValueError("chunk missing CRLF")
        total += n
        parts.append(buf[p:p + n])
        p += n + 2


def _bad_path(c):
    raise HTTPException(400, "control character in the path")


def _default_not_found(c):
    return c.text("404 Not Found", 404)


def _default_on_error(err, c):
    log.error("unhandled error on %s %s", c.req.method, c.req.path, exc_info=err)
    if c.app is not None and c.app.debug:  # development only: show the traceback in the browser
        import traceback
        return c.text("".join(traceback.format_exception(err)), 500)
    return c.text("Internal Server Error", 500)


# ---- process management -------------------------------------------------------
def _app_name(app):
    main = sys.modules.get("__main__")
    for k, v in vars(main).items():
        if v is app:
            return main.__name__, k
    for modname, mod in list(sys.modules.items()):
        for k, v in vars(mod).items() if mod else ():
            if v is app:
                return modname, k
    raise RuntimeError("app must be a module-level variable to run on Windows")


def _spawn_target(modname, attr, ls, opts, ev, pubsub=None, heartbeat=None, accept_lock=None):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # console Ctrl-C hits every process; only the master reacts
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    _apply_selector_override()
    mod = sys.modules.get("__mp_main__") if modname == "__main__" else None
    if mod is None:
        import importlib
        mod = importlib.import_module(modname)
    import multiprocessing
    master = multiprocessing.parent_process()
    getattr(mod, attr)._loop(ls, stop_event=ev, pubsub=pubsub, heartbeat=heartbeat,
                             orphaned=lambda: not master.is_alive(), accept_lock=accept_lock, **opts)
    os._exit(0)  # don't wait for stream threads still inside a generator


def _cgroup_cpu_limit():
    """CPU quota of this container in CPUs (cgroup v2 or v1), or None when unlimited"""
    try:
        quota, period = open("/sys/fs/cgroup/cpu.max").read().split()[:2]
        return None if quota == "max" else int(quota) / int(period)
    except (OSError, ValueError):
        pass
    try:
        quota = int(open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read())
        period = int(open("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read())
        return quota / period if quota > 0 else None
    except (OSError, ValueError):
        return None


def default_workers():
    """CPUs this process may really use: affinity mask, capped by a container CPU quota.
    Under a quota, measured best is 2 workers up to 1 CPU (one overlaps the other's I/O waits)."""
    n = os.process_cpu_count() if hasattr(os, "process_cpu_count") else (
        len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()) or 1
    quota = _cgroup_cpu_limit()
    if quota is not None:
        import math
        n = min(n, max(2, math.ceil(quota)))
    return n


def _relay_tree(workers, seq):
    """One pair per tree edge. The master keeps both ends for worker restarts."""
    links = [[] for _ in range(workers)]
    try:
        for child in range(1, workers):
            parent = (child - 1) // 2
            a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET) if seq else socket.socketpair()
            links[parent].append(a)
            links[child].append(b)
            for x in (a, b):
                with __import__("contextlib").suppress(OSError):
                    x.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
                    x.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    except OSError:
        for row in links:
            for sock in row:
                sock.close()
        raise
    return links


def serve(app, port=3000, host="0.0.0.0", workers=None, backlog=2048, worker_timeout=30.0, **opts):
    """run `app` on worker processes until SIGTERM/SIGINT, then drain and return.
    worker_timeout: a worker whose event loop has not turned for this many seconds (an inline handler
    that blocks or spins) is killed and replaced; 0 turns the watchdog off.
    opts: idle_timeout, request_timeout, write_timeout, max_conn, grace, access_log, threads,
    max_buffered, max_queue, metrics_interval, ws_ping, ws_max_pending (see Hayabusa._loop)."""
    if opts.get("threads", 512) < 1 or opts.get("max_queue", 512) < 0 or opts.get("metrics_interval", 0) < 0:
        raise ValueError("threads must be positive and max_queue and metrics_interval nonnegative")
    workers = workers or int(os.environ.get("WEB_CONCURRENCY", 0)) or default_workers()
    os.environ["HAYABUSA_WORKERS"] = str(workers)  # each worker's Database takes its share of the connections
    fork = hasattr(os, "fork") and os.environ.get("HAYABUSA_SPAWN") != "1"
    # Linux: one SO_REUSEPORT socket per worker so the kernel spreads connections evenly (a shared
    # socket lets one worker win most accepts). All are opened here, so a busy port fails fast and a
    # restarting worker's queue is kept by the master.
    per_worker = fork and sys.platform.startswith("linux") and hasattr(socket, "SO_REUSEPORT")
    socks = []
    for _ in range(workers if per_worker else 1):
        ls = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
        if os.name == "nt":  # stop another process from binding the same port (Windows allows it by default)
            ls.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if per_worker:
            ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        try:
            ls.bind((host, port))
        except OSError:
            for x in socks:
                x.close()
            raise
        ls.listen(backlog)
        socks.append(ls)
    log.info("listening on http://%s:%d with %d workers", host, port, workers)
    relay = None
    try:
        if app.debug:
            from ipaddress import ip_address
            address = socks[0].getsockname()[0]
            if not ip_address(address).is_loopback:
                log.warning("debug server bound to %s: clients can see tracebacks. "
                            "Use a loopback address or turn off debug mode.", address)
        _apply_selector_override()
        if workers > 1:
            seq = hasattr(socket, "SOCK_SEQPACKET") and os.name != "nt"  # reliable + keeps message boundaries
            if seq:
                try:  # macOS defines SOCK_SEQPACKET but refuses it on Unix sockets (EPROTONOSUPPORT)
                    for x in socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET):
                        x.close()
                except OSError:
                    seq = False
            relay = (_relay_tree(workers, seq), seq)
        if fork:
            _serve_fork(app, socks, workers, opts, relay, worker_timeout)
        else:
            _serve_spawn(app, socks[0], workers, opts, relay, worker_timeout)
    finally:
        for listener in socks:
            listener.close()
        if relay:
            for links in relay[0]:
                for channel in links:
                    channel.close()


def _apply_selector_override():
    """HAYABUSA_SELECTOR=select forces select(), the only selector on Windows, for testing elsewhere"""
    if os.environ.get("HAYABUSA_SELECTOR") == "select":
        selectors.DefaultSelector = selectors.SelectSelector


BOOT_ATTEMPTS = 5  # a worker slot that fails to start this many times in a row stops the server


def _serve_fork(app, socks, workers, opts, relay=None, worker_timeout=0):
    import multiprocessing
    kids = {}  # pid -> (start time, worker index)
    stopping = [False]
    STOP = (signal.SIGTERM, signal.SIGINT)
    master = os.getpid()
    beats = multiprocessing.RawArray("d", workers)  # shared memory: each worker's last loop turn (monotonic)
    boot_fails = [0] * workers  # consecutive exits before the first heartbeat, per worker slot
    failed = []
    deadline = [0.0]  # when stopping: workers still alive after this are killed

    def spawn(i):
        ls = socks[i % len(socks)]
        t = beats[i] = time.monotonic()
        # Stop signals wait while a worker is forked. One that arrived in between would miss the new worker,
        # or reach it while it still has the master's handler; either way that worker would never stop.
        signal.pthread_sigmask(signal.SIG_BLOCK, STOP)
        pid = os.fork()
        if pid == 0:
            for j, other in enumerate(socks):  # each worker keeps only its own socket
                if other is not ls:
                    other.close()
            code = 0
            try:
                for sig in STOP:  # until the loop installs its handlers, a stop signal ends this new worker
                    signal.signal(sig, signal.SIG_DFL)
                signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP)
                pubsub = None
                if relay:
                    links, seq = relay
                    mine = links[i]
                    for row in links:  # keep only this worker's channel ends
                        for x in row:
                            if row is not mine:
                                x.close()
                    pubsub = (mine, seq)
                signal.signal(signal.SIGALRM, signal.SIG_DFL)
                app._loop(ls, pubsub=pubsub, heartbeat=(beats, i, worker_timeout), orphaned=lambda: os.getppid() != master, **opts)
            except BaseException:
                log.exception("worker crashed")
                code = 1
            finally:
                os._exit(code)
        kids[pid] = (t, i)  # beats[i] still equal to t when it exits = it never reached its event loop
        signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP)

    def stop(*_):
        if not stopping[0]:
            stopping[0] = True
            deadline[0] = time.monotonic() + opts.get("grace", 10.0) + 2
            signal.setitimer(signal.ITIMER_REAL, 1, 1)  # the watchdog enforces the deadline
            log.info("shutting down: draining workers")
        for pid in kids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def watchdog(*_):  # runs in the master once a second (os.wait() below resumes after it)
        now = time.monotonic()
        if stopping[0] and now > deadline[0]:
            for pid in kids:  # still busy after the grace period (a handler that never returns): end it
                log.error("worker %d did not stop in time: killing it", pid)
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            deadline[0] = now + 5
            return
        for pid, (_, i) in kids.items():
            if worker_timeout and now - beats[i] > worker_timeout:
                log.error("worker %d is not responding (stuck for %.0f s): killing it", pid, now - beats[i])
                beats[i] = now  # one kill per hang
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    signal.signal(signal.SIGALRM, watchdog)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    for i in range(workers):
        spawn(i)
    if worker_timeout:
        signal.setitimer(signal.ITIMER_REAL, 1, 1)
    while kids:
        try:
            pid, status = os.wait()
        except ChildProcessError:
            break
        info = kids.pop(pid, None)
        if info is not None and not stopping[0]:
            i = info[1]
            boot_fails[i] = boot_fails[i] + 1 if beats[i] == info[0] else 0
            if boot_fails[i] >= BOOT_ATTEMPTS:
                log.critical("worker failed to start %d times in a row: stopping the server", boot_fails[i])
                failed.append(1)
                stop()
                continue
            log.warning("worker %d exited (status %d); restarting", pid, status)
            if time.monotonic() - info[0] < 1:
                time.sleep(1)  # crash loop: don't spin
            if not stopping[0]:  # a stop signal may have come during that sleep
                spawn(info[1])
    signal.setitimer(signal.ITIMER_REAL, 0)
    if failed:
        raise RuntimeError("workers fail to start; see the log above")


def _serve_spawn(app, ls, workers, opts, relay=None, worker_timeout=0):
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    ev = ctx.Event()
    accept_lock = ctx.Lock() if workers > 1 else None  # see _accept
    modname, attr = _app_name(app)
    beats = ctx.RawArray("d", workers)
    boot_mark, boot_fails = [0.0] * workers, [0] * workers

    def start(i):
        pubsub = (relay[0][i], relay[1]) if relay else None
        boot_mark[i] = beats[i] = time.monotonic() + 30  # a spawned worker imports the app first: allow for a slow start
        p = ctx.Process(target=_spawn_target, args=(modname, attr, ls, opts, ev, pubsub, (beats, i, worker_timeout), accept_lock),
                        daemon=True)
        p.start()
        return p
    def on_stop(*_):
        raise KeyboardInterrupt
    if hasattr(signal, "SIGBREAK"):  # Windows Ctrl-Break / CTRL_BREAK_EVENT
        signal.signal(signal.SIGBREAK, on_stop)
    signal.signal(signal.SIGTERM, on_stop)  # service managers and `docker stop`: drain like Ctrl-C
    procs = [start(i) for i in range(workers)]
    failed = False
    try:
        while True:
            time.sleep(1)
            for i, p in enumerate(procs):
                if worker_timeout and p.is_alive() and time.monotonic() - beats[i] > worker_timeout:
                    log.error("worker %d is not responding: killing it", p.pid)
                    p.kill()
                    p.join(5)
                if not p.is_alive():
                    boot_fails[i] = boot_fails[i] + 1 if beats[i] == boot_mark[i] else 0
                    if boot_fails[i] >= BOOT_ATTEMPTS:
                        log.critical("worker failed to start %d times in a row: stopping the server", boot_fails[i])
                        failed = True
                        raise KeyboardInterrupt
                    log.warning("worker %d exited (code %s); restarting", p.pid, p.exitcode)
                    procs[i] = start(i)
    except KeyboardInterrupt:
        log.info("shutting down: draining workers")
        ev.set()
        _drain_spawned(procs, opts.get("grace", 10.0))
        if failed:
            raise RuntimeError("workers fail to start; see the log above")


def _drain_spawned(procs, grace):
    """All workers received the stop event together. Share both wait budgets."""
    deadline = time.monotonic() + grace + 2
    for proc in procs:
        proc.join(max(0, deadline - time.monotonic()))
    stuck = [proc for proc in procs if proc.is_alive()]
    for proc in stuck:
        proc.kill()
    deadline = time.monotonic() + 1
    for proc in stuck:
        proc.join(max(0, deadline - time.monotonic()))
