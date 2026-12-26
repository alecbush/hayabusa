"""hayabusa.middleware: the middleware most sites need. Each function returns a middleware for app.use().

    from hayabusa import middleware as mw

    app.use(mw.secure_headers())
    app.use(mw.csrf())
    app.use(mw.session(os.environ["SECRET_KEY"]))
    app.use("/api/*", mw.cors(origins=["https://app.example.com"]))
"""
import base64
import hashlib
import hmac
import json
import time
from urllib.parse import urlsplit

from .server import Context, HTTPException

__all__ = ["cors", "csrf", "secure_headers", "session", "sign", "unsign"]


def secure_headers(hsts=True, frame="DENY", referrer="strict-origin-when-cross-origin", csp=None):
    """response headers that turn on browser protections. hsts only reaches browsers over HTTPS and tells
    them to refuse plain HTTP for a year, so leave it on only for sites that are HTTPS-only.
    csp: a Content-Security-Policy string, e.g. "default-src 'self'"."""
    built = Context(None)  # the header lines, checked and encoded once: doing it per request cost 4-5 us
    built.header("X-Content-Type-Options", "nosniff")
    built.header("X-Frame-Options", frame)
    built.header("Referrer-Policy", referrer)
    if hsts:
        built.header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if csp:
        built.header("Content-Security-Policy", csp)
    lines = tuple(built._hdrs)

    def mw(c, next):  # headers go on before next() so error responses carry them too
        if c._hdrs is None:
            c._hdrs = list(lines)
        else:
            c._hdrs.extend(lines)
        return next()
    return mw


def cors(origins="*", methods="GET, POST, PUT, PATCH, DELETE, OPTIONS, QUERY", headers=None, credentials=False,
         max_age=600):
    """Cross-Origin Resource Sharing. origins: "*" or a list of allowed origins. With credentials=True
    (cookies, Authorization) list the origins: browsers refuse "*" there, and so does this function."""
    if credentials and origins == "*":
        raise ValueError("cors(credentials=True) needs an explicit list of origins")
    origins = _origin_list(origins)

    def mw(c, next):
        origin = c.req.header("origin")
        if origins != "*":  # on every answer: a cache must not give one made for another origin, or for none
            c.header("Vary", "Origin")
        if origin is None or (origins != "*" and origin not in origins):
            return next()  # not a cross-origin browser request, or not allowed: no CORS headers, the browser blocks it
        c.header("Access-Control-Allow-Origin", "*" if origins == "*" else origin)
        if credentials:
            c.header("Access-Control-Allow-Credentials", "true")
        if c.req.method != "OPTIONS" or c.req.header("access-control-request-method") is None:
            return next()  # headers are already set, so error responses are readable cross-origin too
        c.header("Access-Control-Allow-Methods", methods)  # preflight: answer it here
        c.header("Access-Control-Allow-Headers", headers or c.req.header("access-control-request-headers") or "*")
        c.header("Access-Control-Max-Age", max_age)
        return (204, b"", None)
    return mw


def csrf(origins=()):
    """reject state-changing requests (anything but GET/HEAD/OPTIONS/QUERY) that a browser sends from another
    site. Uses the Sec-Fetch-Site and Origin headers, so forms need no token. Requests without either
    header (curl, server-to-server) pass: they carry no browser cookies to abuse.
    origins: other origins allowed to post here, e.g. ["https://admin.example.com"]."""
    origins = _origin_list(origins)

    def mw(c, next):
        if c.req.method not in ("GET", "HEAD", "OPTIONS", "QUERY"):
            h = c.req.header
            origin, site = h("origin"), h("sec-fetch-site")
            if origin in origins:
                pass
            elif site is not None:
                if site not in ("same-origin", "none"):
                    raise HTTPException(403, "cross-site request blocked")
            elif origin is not None and urlsplit(origin).netloc.lower() != (h("host") or "").lower():
                raise HTTPException(403, "cross-site request blocked")
        return next()
    return mw


def _origin_list(origins):
    """one origin given as a string -> a list of it: `origin in "https://a.example.com"` would be a substring test"""
    return [origins] if isinstance(origins, str) and origins != "*" else origins


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign(secret, obj):
    """-> "payload.timestamp.signature": JSON `obj` readable by anyone, changeable only with `secret`"""
    body = "%s.%x" % (_b64(json.dumps(obj, separators=(",", ":")).encode()), int(time.time()))
    return body + "." + _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())


def unsign(secret, token, max_age=None):
    """-> the object passed to sign(), or None if the token was changed, is malformed, or is too old"""
    try:
        body, _, sig = token.rpartition(".")
        if not hmac.compare_digest(sig, _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())):
            return None
        payload, _, ts = body.partition(".")
        if max_age is not None and time.time() - int(ts, 16) > max_age:
            return None
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError, AttributeError):
        return None


def session(secret, cookie="session", max_age=14 * 86400, secure=False, same_site="Lax"):
    """a dict per visitor at c.get("session"), kept in a signed cookie (no server-side storage).
    The visitor can read it but not change it: store ids and flags, never secrets, and keep it under
    ~3 KB. secret: at least 32 random bytes or characters, the same on every worker and server.
    secure=True sends the cookie over HTTPS only: set it in production."""
    if isinstance(secret, str):
        secret = secret.encode()
    if len(secret) < 32:
        raise ValueError("session secret must be at least 32 bytes")
    # a key of its own: a token the app made with sign(secret, ...), such as a reset link, is no session cookie
    secret = hmac.new(secret, b"session:" + cookie.encode(), hashlib.sha256).digest()

    def mw(c, next):
        raw = c.req.cookie(cookie)
        data = unsign(secret, raw, max_age) if raw else None
        if not isinstance(data, dict):
            data = {}
        before = json.dumps(data, sort_keys=True)
        c.set("session", data)
        try:
            return next()
        finally:  # also when the handler raises: a sign-in or sign-out before the error still counts
            if not data:
                if raw:
                    c.cookie(cookie, "", max_age=0, secure=secure, same_site=same_site)
            elif json.dumps(data, sort_keys=True) != before:
                c.cookie(cookie, sign(secret, data), max_age=max_age, secure=secure, same_site=same_site)
    return mw
