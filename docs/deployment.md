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
- **Database.** The Compose example runs migrations separately and gives the web service a dedicated role with data access. Use a dedicated database for this demo. Confirm certificate verification for remote databases.
- **Releases.** Protect release tags and restrict the GitHub `pypi` environment to approved release tags and reviewers. Both packages require PyPI trusted publishing. Register `publish.yml` for `hayabusa` and `publish-core.yml` for `hayabusa-core`, each with the `pypi` environment. Once verified, retire the old `PYPI_API_TOKEN` if it was used only for these workflows.

Only the publish job can request an OIDC token. It downloads the build artifacts after CI and build checks succeed. A manual branch run tests the build without publishing. To publish, push or manually select a tag matching the package version (`vX.Y.Z` or `core-vX.Y.Z`).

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
| `max_queue` | 512 | extra outstanding threaded requests per worker above the thread count, 0 for no extra slots |
| `metrics_interval` | 0 | log worker metrics every N seconds, 0 disables handler timing and periodic logging |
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

A worker admits up to `threads + max_queue` threaded requests, including running handlers. An excess request gets 503 immediately. A queued request also has a deadline of `request_timeout`. Stream generators share the pool and count separately from this admission limit. A disconnected handler keeps its slot and its body budget until the pool returns it. Set timeouts on outgoing calls.

`max_buffered` covers uploads in progress and the bodies of admitted threaded requests. It is not a process memory limit. Account for threads, headers, application objects, streaming generators, database results and responses as well. Measure resident memory at your expected concurrency before setting container limits. Run `python tests/soak_threaded.py 480` on Linux with the wheel installed to check a single worker under sustained uploads, streams and health checks.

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

For the repository demos, publish the port on the host's loopback interface with `docker run -p 127.0.0.1:3000:3000 hayabusa`.
The container listens on all interfaces internally. Keep it on a trusted Docker network and leave the demos out of public proxy routes.

`hayabusa new` writes this Dockerfile:

```dockerfile
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=3000
ENV DATABASE_URL=sqlite:////var/lib/hayabusa/app.db
WORKDIR /app
RUN useradd --system --uid 10001 app && install -d -o app -m 0700 /var/lib/hayabusa
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# .dockerignore selects the application files.
COPY . .
RUN chmod -R u=rwX,go=rX /app
USER app
EXPOSE 3000
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=2s CMD python -c "import os, urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.getenv('PORT', '3000'), timeout=2).close()"
# exec form: python is PID 1 and gets SIGTERM itself, so in-flight requests drain on `docker stop`
CMD ["python", "app.py"]
```

Keep the generated `.dockerignore` with the Dockerfile. It excludes everything by default and includes the application, models, requirements, Python migrations, templates and static files. Add rules for new modules or packages before the final exclusions. Keep credentials outside these directories, especially the public static folder. The repository demos use a separate allowlist at the repository root.

Both images run as UID 10001. Root owns `/app`, including the source and static files. Store uploads and other mutable data outside that tree. The default SQLite database is `/var/lib/hayabusa/app.db` inside the container. Mount a named volume with `-v hayabusa-data:/var/lib/hayabusa` to retain data across container replacements. For a bind mount, make the directory writable by UID 10001 with mode `0700`. A runtime `DATABASE_URL` overrides this default, as in the PostgreSQL Compose example.

When upgrading an existing container, stop writes and back up the SQLite database before removing the old container. Restore the backup from the old `/app/app.db` location into the new data volume and give UID 10001 ownership. Existing scaffold projects need to update both their Dockerfile and their `.dockerignore`. Outside Docker, the default remains `app.db` in the working directory.

Three details matter:

- **`CMD` in exec form.** Python is then process 1 and receives SIGTERM itself. With `CMD python app.py` a shell would swallow the signal and Docker would kill the server after its timeout, dropping requests.
- **A non-root user.**
- **CPU limits are respected.** The default worker count follows the container's CPU quota, not the host's core count.

`deploy/compose.yml` runs the example API with PostgreSQL 16. Set two different secrets through the environment, `PGPASSWORD` for database administration and `APP_DB_PASSWORD` for the application. Then run `docker compose -f deploy/compose.yml up --build --wait`. The one-shot `migrate` service applies the schema, creates the `hayabusa_api` login if needed and grants access to the example tables and sequences. The application receives only its own password. Existing roles keep their passwords. Rotate those in PostgreSQL before updating the corresponding environment variable.

Use `/healthz` for liveness and `/readyz` to check database access. Compose checks readiness. Keep the demo private. It has no authentication. Generated projects pin the version of Hayabusa used by `hayabusa new`. For an unpublished build, supply that wheel to your package index or Docker build.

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

## Worker and database metrics

Set `app.listen(metrics_interval=30)` to emit a JSON object after `worker metrics` in the INFO log per worker. Aggregate by process ID and instance. Counters start over when a worker restarts.

- `app.worker_stats()` returns a copy of the most recent one-second sample, or an empty dict before the first sample. It includes connections, WebSockets, started pool threads, approximate queue depth (including stream pulls), outstanding threaded requests, threaded body bytes, total buffered input and pending HTTP output. `overload_503_total` counts requests refused for upload budget, threaded capacity or queue timeout. It excludes 503 responses returned by application code.
- With metrics enabled, `handlers_total`, `handler_5xx_total` and `handler_seconds_total` count completed handlers and middleware. Durations exclude queueing, streaming and network writes. Use proxy timings for end-to-end percentiles.
- `db.pool_stats()` reports the per-process connection limit (0 means per-thread), open connections, busy holders and threads acquiring a connection. Sampling makes no database query.

No metrics URL is registered. Keep diagnostics private. A single HTTP request samples only the worker that answered it.

## Scaling out

Each server is independent, so add servers behind the load balancer. Two things are per server and need a shared service once you have more than one:

- **WebSocket publish/subscribe** reaches the workers of one server. Bridge servers through a broker ([WebSockets](websockets.md#publish-and-subscribe)).
- **In-memory caches** exist per worker. Use a shared cache when values must agree.
- **Database connections** add up: at most 64 per server by default, split across its workers, so `servers x 64` in all. Cap them per worker with `max_connections` in the database URL ([Connections](database.md#connections-threads-and-processes)), or put a pooler such as PgBouncer in front.
- **Migrations** may run on every server at start: a database lock makes them take turns on PostgreSQL and MySQL ([Migrations](migrations.md)).

Sessions are signed cookies and need no shared store.
