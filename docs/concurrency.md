# Concurrency: workers, inline handlers and `@threaded`

Hayabusa is synchronous from top to bottom. There is no `async`, no `await`, and no event loop for you to manage. This page explains how it still serves thousands of connections, and the one decision you make per handler.

## The model

```
                    master process: opens the port, starts workers, restarts them, watches for hangs
                       |
     +-----------------+-----------------+
     |                 |                 |
  worker 1          worker 2          worker N        one per usable CPU
  event loop        event loop        event loop      accepts, parses, runs inline handlers, writes
  thread pool       thread pool       thread pool     runs @threaded handlers and stream generators
```

Each worker is one process with one event loop. The loop does all the network I/O for the worker's connections without blocking. On Linux every worker has its own listening socket (`SO_REUSEPORT`), so the kernel spreads new connections evenly.

## Inline handlers

By default a handler runs on the event loop itself. Nothing is handed to another thread, which is why it is fast.

The cost: while an inline handler runs, its worker does nothing else. Ten milliseconds in a handler is ten milliseconds in which that worker accepts no connection and answers no other request.

Use inline handlers for work that never waits: reading the request, computing, rendering a template from data you already hold, returning cached values.

## `@threaded` handlers

```python
from hayabusa import threaded

@app.get("/orders/:id")
@threaded
def order(c):
    return c.json(Order.get(id=int(c.req.param("id"))))
```

A `@threaded` handler, together with the middleware in front of it, runs on the worker's thread pool. The event loop parks the connection, keeps serving everyone else, and sends the response when the handler returns. Requests pipelined on one connection are still answered in order.

Mark a handler `@threaded` when it does anything that can wait:

- a database query,
- an HTTP call to another service,
- reading or writing files,
- `time.sleep()`, locks, queues, subprocesses.

For an app where nearly every handler does this, set it once:

```python
app = Hayabusa(threaded=True)
```

The cost is a thread hand-off per request. In the [benchmarks](benchmarks.md) a trivial handler answers about 30% fewer requests threaded than inline (85,000 per second against 120,000 in pure Python), which is still more than half of the other frameworks manage inline. Next to a database query the difference disappears.

### Thread safety

Threaded handlers in one worker run at the same time, so code they share must be thread-safe.

- The [ORM](db.md) gives each thread its own database connection. You do not need a lock around queries.
- Module-level dicts and lists that handlers change need a `threading.Lock`.
- Each worker is a separate process with its own memory. A cache held in a Python variable exists once per worker.
- [WebSocket](websockets.md) methods and `app.publish()` may be called from any thread.
- Hayabusa is tested on standard CPython, which runs one thread at a time. The free-threaded build (`python3.13t`) is not tested.

### How many threads

The pool has up to 512 threads per worker by default (`app.listen(threads=512)`); threads start as requests need them and stay for the next burst. An idle thread costs about 20 KB of memory. Database connections are capped separately, at 64 per server by default, split across its workers ([Connections](database.md#connections-threads-and-processes)), so a thread that waits on another service holds no connection.

The right number depends on how long handlers wait:

- **Long waits** (an AI model, a slow service, `time.sleep()`): a waiting thread costs next to nothing, and each one is a request in progress. With the default, two workers run 1,024 such requests at once. On a box with 1 CPU and 512 MB, 1,000 concurrent requests that each waited 10 s on another service all finished in 10.8 s, using 117 MB, while a plain route kept answering in under 3 ms for 99% of requests (`bench/slow_calls.py`).
- **Short waits** (queries that return in under a millisecond), when nothing waits long: fewer threads, about 8, do more. Threads that all have work take turns on Python's interpreter lock, and every turn costs a switch. In the [PostgreSQL benchmark](benchmarks.md#postgresql) the ORM ran 13,500 updates per second with 8 threads per worker and 8,900 with 64.

Size the thread pool for your workload and downstream limits. For example, a database service with 16 connections per worker can start with `threads=16, max_queue=32` and measure latency before increasing either limit. If the system refuses a new thread (memory, `ulimit -u`, a container's process limit), the worker logs it and goes on with the threads it has.

## Workers

`app.listen()` chooses the number of workers in this order:

1. `app.listen(workers=N)`
2. the `WEB_CONCURRENCY` environment variable
3. the CPUs the process may use: its affinity mask, capped by the container's CPU quota, with a minimum of two under a quota

## Safety nets

- **Crashed worker.** The master starts a replacement. If a worker dies within a second of starting, the master waits a second first. A worker that fails to start 5 times in a row stops the server with an error, so a broken deploy fails visibly instead of restarting forever.
- **Hung worker.** Each worker stamps a heartbeat once a second. When an inline handler blocks or loops and the heartbeat is older than `worker_timeout` (30 seconds by default), the master kills that worker and starts a new one. `app.listen(worker_timeout=0)` turns this off.
- **Dead master.** If the master is killed, the workers notice within a second and shut down, so a restart never leaves old workers serving the port.
- **Slow or hostile clients.** A request must arrive within `request_timeout`, an idle connection is closed after `idle_timeout`, and a client that does not read is dropped after `write_timeout`. These cost the worker nothing while they wait.
- **Out of file descriptors.** When the worker reaches its open-file limit it stops accepting for a second at a time, logs the error, and leaves new connections waiting in the kernel queue instead of spinning the CPU. Raise the limit (`ulimit -n`, `LimitNOFILE=` in systemd) above `max_conn`.
- **Memory.** Each worker holds at most `max_buffered` bytes of request bodies (16 MB by default) and answers 503 beyond that, instead of growing until the system kills it. Unsent responses have the same budget: beyond it, the clients that have not read for a second are dropped, largest response first. Send large files with `app.static()` or `c.stream()`, which hold one chunk at a time.
- **Shutdown.** A worker still busy 2 seconds after `grace` is killed, so a stuck handler cannot keep the server from stopping.

A `@threaded` handler that never returns holds one pool thread forever, because Python cannot kill a thread. Once its client has gone and the connection has been quiet for `idle_timeout`, the connection is closed, but the thread stays busy. The worker admits at most `threads + max_queue` threaded requests (default 1,024). Further threaded requests get 503. A request that has waited `request_timeout` for one gets 503, and the worker goes on serving. Give outgoing calls a timeout. The ORM does by default: 5 seconds to connect and 10 seconds per query on PostgreSQL.

## What about `async`?

Async frameworks handle many waiting requests on one thread, at the price of two kinds of function, async-only libraries, and one slow synchronous call stalling everything. Hayabusa makes the opposite trade: ordinary blocking code and any library you like, with threads for the handlers that wait. For WebSockets, where connections stay open for a long time, the event loop holds the connections and no thread is tied up while they are idle. A `c.stream()` generator is different: it holds a pool thread for as long as it waits for its next piece, so each open server-sent-events stream takes one of the worker's `threads`. For many long-lived pushes to browsers, use `c.push()`, which holds no thread while it waits, or WebSockets.
