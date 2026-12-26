# Deployment

`python app.py` is the production server. It starts a master process that opens the port, one worker per usable CPU, and supervises them. This page covers what to put around it.

## Checklist

1. Run behind a reverse proxy or load balancer that terminates TLS. Hayabusa speaks plain HTTP/1.1.
2. Use a process manager (systemd, Docker, Kubernetes) that restarts the master and stops it with SIGTERM.
3. Mark handlers that wait (database, HTTP calls) as `@threaded`, or create the app with `Hayabusa(threaded=True)`.
4. Keep `debug` off. It is off unless `HAYABUSA_DEBUG=1` is set or you pass `debug=True`.
5. Add `mw.secure_headers()`, `mw.csrf()` and, for sessions, a secret from the environment with `secure=True`. See [Middleware](middleware.md).
6. Expose a health route and point the load balancer at it.
7. Set `DATABASE_URL` with `sslmode=verify-full` when the database is on another host.

## Verify production controls

- **Network boundary.** The Compose example publishes the app on loopback. Keep it private behind the TLS proxy. Verify HTTPS and certificate renewal at the public hostname.
- **Browser sessions.** Enable `mw.secure_headers()` and `mw.csrf()` for cookie-based browser apps. Check an HTTPS sign-in response for `Secure`, `HttpOnly` and the intended `SameSite` policy. Signed cookie contents are readable by the client. Keep sensitive data on the server.
- **Deployment secrets.** Supply the same randomly generated session secret to every replica through your deployment's secret store. For the chat example, set `CHAT_SECRET` and `CHAT_SECURE_COOKIE=1`. Replace demo accounts before exposing the app.
- **Database.** The Compose example uses the Postgres bootstrap role for the demo. Use a dedicated application role in production and grant schema changes separately to the migration job. Confirm certificate verification for remote databases.
- **Releases.** Check the GitHub `pypi` environment's permitted refs and reviewers. Confirm the corresponding PyPI trusted publisher settings for each package before releasing.

## Configuration

Environment variables, read by `app.listen()`:

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | 3000 | port to listen on |
| `HOST` | `0.0.0.0` | address to bind; `::` for IPv6 |
| `WEB_CONCURRENCY` | usable CPUs | number of worker processes |
| `HAYABUSA_DEBUG` | off | `1`: reload changed templates and show tracebacks in 500 responses; never in production |

Arguments to `app.listen()` override the environment. All of them are optional.

| Argument | Default | Meaning |
|---|---|---|
| `port`, `host`, `workers` | see above | |
| `threads` | 512 | most threads per worker for `@threaded` handlers and streams, started as needed; see [how many](concurrency.md#how-many-threads) |
| `worker_timeout` | 30 s | replace a worker whose event loop has been stuck this long; 0 disables |
| `request_timeout` | 30 s | time a client has to send a complete request |
| `idle_timeout` | 15 s | time a keep-alive connection may sit idle |
| `write_timeout` | 30 s | time a client may go without reading its response |
| `grace` | 10 s | time in-flight requests get to finish at shutdown |
| `max_conn` | 10000 (500 on Windows) | open connections per worker; more are refused |
| `max_buffered` | 16 MB | request-body bytes one worker holds at once (beyond it, 503), and unsent response bytes (beyond it, readers stalled for a second are dropped) |
| `access_log` | off | one line per request on stdout |
| `ws_ping` | 20 s | WebSocket ping interval and dead-connection timeout |
| `ws_max_pending` | 4 MB | unsent bytes per WebSocket before a slow reader is dropped |
| `backlog` | 2048 | listen queue length |

Request limits are attributes of the app: `app.max_body` (10 MB), `app.max_header` (16 KB), `app.max_headers` (100).

Size the container's memory for about `workers x (20 MB + 3 x max_buffered)` plus your own data.

## Health checks

```python
app.get("/healthz", lambda c: c.text("ok"))
```

Keep this route inline and free of I/O. It then answers as long as the worker's event loop turns, which is the thing a liveness check should measure. If you also want a readiness check that includes the database, make it a second, `@threaded` route, so that a slow database cannot make the liveness check fail and get healthy containers restarted.

## Shutdown and restarts

On SIGTERM or SIGINT (Ctrl-Break on Windows) the server:

1. stops accepting connections,
2. closes idle keep-alive connections and sends WebSockets close code 1001,
3. lets in-flight requests and streams finish, for up to `grace` seconds,
4. kills a worker still busy 2 seconds after that (a handler that never returns),
5. exits with status 0.

If a worker fails to start 5 times in a row (it exits before its event loop runs, for example because a route does not compile), the server stops and `app.listen()` raises `RuntimeError`, so the process exits with an error your process manager can see.

Give your process manager a stop timeout longer than `grace` (for example `stop_grace_period: 15s` in Compose, `TimeoutStopSec=15` in systemd, `terminationGracePeriodSeconds: 15` in Kubernetes).

For a deploy without dropped requests, start the new version, wait for its health check, switch the load balancer over, and then stop the old version. A rolling update in Kubernetes or a blue/green switch does exactly this.

## Docker

`hayabusa new` writes this Dockerfile:

```dockerfile
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=3000
WORKDIR /app
RUN useradd --system --uid 10001 app && chown app /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=app . .
USER app
EXPOSE 3000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=2s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:3000/healthz', timeout=2)"
CMD ["python", "app.py"]
```

Next to it is a `.dockerignore`. `COPY . .` takes the whole folder, so a project without that file puts `.env`, the development database and `.git` into the image. Add your own secret files to it.

Three details matter:

- **`CMD` in exec form.** Python is then process 1 and receives SIGTERM itself. With `CMD python app.py` a shell would swallow the signal and Docker would kill the server after its timeout, dropping requests.
- **A non-root user.**
- **CPU limits are respected.** The default worker count follows the container's CPU quota, not the host's core count.

`deploy/compose.yml` in this repository runs the example API with PostgreSQL.

## systemd

```ini
[Unit]
Description=mysite
After=network.target

[Service]
User=mysite
WorkingDirectory=/srv/mysite
EnvironmentFile=/etc/mysite.env
ExecStart=/srv/mysite/venv/bin/python app.py
Restart=always
RestartSec=1
KillSignal=SIGTERM
TimeoutStopSec=15
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/srv/mysite/data

[Install]
WantedBy=multi-user.target
```

Put `PORT`, `DATABASE_URL` and `SECRET_KEY` in `/etc/mysite.env`, readable only by root.

## Reverse proxy

The proxy terminates TLS, serves HTTP/2 and HTTP/3 to browsers, compresses responses, and can serve the static folder directly.

Caddy:

```
example.com {
    encode zstd gzip
    reverse_proxy 127.0.0.1:3000
}
```

nginx:

```nginx
upstream app { server 127.0.0.1:3000; keepalive 64; }

server {
    listen 443 ssl;
    http2 on;
    server_name example.com;
    # ssl_certificate ...; ssl_certificate_key ...;
    client_max_body_size 10m;

    location / {
        proxy_pass http://app;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
    }

    location /ws/ {                                 # WebSocket routes
        proxy_pass http://app;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 1h;
    }

    location /events {                              # server-sent events: do not buffer
        proxy_pass http://app;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Connection "";
        proxy_buffering off;
    }
}
```

Forward the original `Host` header. The CSRF middleware and the WebSocket origin check compare it with the browser's `Origin`.

Bind the app to `127.0.0.1` (`HOST=127.0.0.1`) when the proxy runs on the same machine, so that nothing reaches it except through the proxy.

## Platforms

| Platform | Workers | Notes |
|---|---|---|
| Linux | forked; one `SO_REUSEPORT` socket each | the kernel balances connections; `epoll` |
| macOS | forked; one shared socket | `kqueue` |
| Windows | spawned; one shared socket | `select`, so at most about 500 connections per worker; keep the `if __name__ == "__main__":` guard around `app.listen()` |

Platform services that set `PORT` (Heroku, Render, Fly.io, Cloud Run, Railway) work without configuration: `app.listen()` reads it.

Hayabusa is a long-running server. It does not run as a WSGI or ASGI application, or on function platforms that invoke a handler per request (AWS Lambda, Cloudflare Workers).

## Logs

Everything goes to the standard streams, as container platforms expect: server events and unhandled exceptions (with tracebacks) to stderr through the `hayabusa` logger, and the access log, when enabled, to stdout as `METHOD path status bytes`. The proxy's access log is usually the better one to keep, since it also has client addresses and timings.

```python
import logging
logging.getLogger("hayabusa").setLevel(logging.WARNING)    # quieter
```

## Scaling out

Each server is independent, so add servers behind the load balancer. Two things are per server and need a shared service once you have more than one:

- **WebSocket publish/subscribe** reaches the workers of one server. Bridge servers through a broker ([WebSockets](websockets.md#publish-and-subscribe)).
- **In-memory caches** exist per worker. Use a shared cache when values must agree.
- **Database connections** add up: at most 64 per server by default, split across its workers, so `servers x 64` in all. Cap them per worker with `max_connections` in the database URL ([Connections](database.md#connections-threads-and-processes)), or put a pooler such as PgBouncer in front.
- **Migrations** may run on every server at start: a database lock makes them take turns on PostgreSQL and MySQL ([Migrations](migrations.md)).

Sessions are signed cookies and need no shared store.
