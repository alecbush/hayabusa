# Middleware

`hayabusa.middleware` holds the middleware most sites need. Each function returns a middleware that you pass to `app.use()`.

```python
import os
from hayabusa import middleware as mw

app.use(mw.secure_headers())
app.use(mw.csrf())
app.use(mw.session(os.environ["SECRET_KEY"], secure=True))
app.use("/api/*", mw.cors(origins=["https://app.example.com"]))
```

Order matters: middleware runs in the order it is registered. Put `secure_headers` first so that every response carries the headers, including errors raised by later middleware.

## Security headers

```python
app.use(mw.secure_headers(csp="default-src 'self'"))
```

| Header | Value | Option |
|---|---|---|
| `X-Content-Type-Options` | `nosniff` | always |
| `X-Frame-Options` | `DENY` | `frame="SAMEORIGIN"` |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | `referrer=` |
| `Strict-Transport-Security` | one year, including subdomains | `hsts=False` |
| `Content-Security-Policy` | not sent unless you pass one | `csp="..."` |

`Strict-Transport-Security` tells browsers to refuse plain HTTP for your domain and all its subdomains for a year. Pass `hsts=False` until every one of them is served over HTTPS.

## CSRF protection

```python
app.use(mw.csrf())
```

Cross-site request forgery is another site making a visitor's browser send a request to yours, with the visitor's cookies attached. `csrf()` rejects such requests with 403. It applies to every method except `GET`, `HEAD`, `OPTIONS` and `QUERY`, so those must not change data.

It checks the `Sec-Fetch-Site` header that current browsers send with every request, and falls back to comparing `Origin` with `Host`. Forms need no hidden token. A request with neither header (curl, another server) passes, since it does not come from a browser holding the visitor's cookies.

To accept posts from another origin you control: `mw.csrf(origins=["https://admin.example.com"])`.

Behind a reverse proxy, make sure the proxy forwards the original `Host` header, or same-origin posts will be rejected.

## Sessions

```python
app.use(mw.session(os.environ["SECRET_KEY"], secure=True))

@app.post("/login")
@threaded
def login(c):
    form = c.req.parseBody()
    user = authenticate(form.get("email"), form.get("password"))
    if user is None:
        raise HTTPException(401, "wrong email or password")
    c.get("session")["uid"] = user.id
    return c.redirect("/", 303)

@app.post("/logout")
def logout(c):
    c.get("session").clear()
    return c.redirect("/", 303)
```

`c.get("session")` is a dict. It is stored in a cookie signed with HMAC-SHA256, so there is no session table and every worker and server can read it.

What that means in practice:

- The visitor can **read** the session but cannot **change** it. Store ids and flags. Never store secrets.
- Keep it small. Browsers limit a cookie to about 4 KB.
- The secret must be at least 32 random bytes, the same on every server, and never committed to the repository. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it signs everyone out.
- A session is valid for `max_age` seconds (14 days by default) after it was last changed.
- Because nothing is stored on the server, one session cannot be revoked on its own. To sign a user out everywhere, keep a version number on the user row, copy it into the session at login, and compare the two on each request.
- Pass `secure=True` in production so the cookie is only sent over HTTPS.

`mw.sign(secret, obj)` and `mw.unsign(secret, token, max_age=None)` make other signed values, such as password-reset or email-confirmation links. `secret` is bytes here. Such a token is never accepted as a session cookie, but nothing else tells one kind of token from another: put the purpose in the value (`{"uid": 7, "purpose": "reset"}`) and check it.

## CORS

Browsers stop a page on one origin from reading responses from another unless the server allows it.

```python
app.use("/api/*", mw.cors(origins=["https://app.example.com"], credentials=True))
```

| Option | Default | Meaning |
|---|---|---|
| `origins` | `"*"` | `"*"` or a list of allowed origins |
| `credentials` | `False` | allow cookies and `Authorization`; needs a list of origins |
| `methods` | the common six and `QUERY` | methods allowed in a preflight |
| `headers` | whatever the browser asks for | request headers allowed in a preflight |
| `max_age` | 600 | seconds a browser may cache a preflight |

Preflight `OPTIONS` requests are answered by the middleware. A request from an origin that is not allowed still runs, but gets no CORS headers, so the browser withholds the response from the page. CORS limits what a page can read; it does not stop the request. Protect state-changing routes with `csrf()` or with tokens.

## Writing your own

A middleware is a function of `(c, next)`. This one limits each client to a number of requests per minute, per worker:

```python
import time

def rate_limit(per_minute):
    hits, window = {}, [0]

    def middleware(c, next):
        key = (c.req.header("x-forwarded-for") or "").split(",")[0].strip()
        minute = int(time.time() // 60)
        if window[0] != minute:           # a new minute: start counting again
            window[0] = minute
            hits.clear()
        hits[key] = hits.get(key, 0) + 1
        if hits[key] > per_minute:
            raise HTTPException(429, "slow down")
        return next()
    return middleware

app.use("/api/*", rate_limit(120))
```

Only trust `X-Forwarded-For` when your own reverse proxy sets it. Each worker counts separately, so the real limit is `per_minute x workers`; for an exact limit, count in a shared store such as Redis or enforce it in the proxy.
