# Changelog

## Unreleased

- Demo and newly generated Docker images keep application code root-owned and limit build inputs. The default SQLite file inside both images moves from `/app/app.db` to `/var/lib/hayabusa/app.db`. Move existing data before switching images.
- `hayabusa dev` defaults to loopback when `HOST` is unset or empty. Debug servers warn when listening beyond loopback. The standalone Docker examples now publish only on loopback.
- Both package workflows publish only from matching version tags using PyPI trusted publishing. Build and test jobs run without publishing privileges.

## 0.5.0

This release includes the changes listed below for the 0.4.0 and 0.3.2 development builds. When upgrading from 0.3.1, review the session and PostgreSQL permission changes before deployment.

### Added

- `db.close_idle()` closes idle pooled connections across threads. Discarded connection holders also close their own sessions, preventing PostgreSQL cleanup warnings.
- Workers limit outstanding threaded requests to `threads + max_queue` and count queued and running request bodies against `max_buffered`. Excess requests receive 503.
- `app.worker_stats()`, `db.pool_stats()` and optional periodic worker metrics via `app.listen(metrics_interval=30)`.
- `migrate check` compares live column types, non-key nullability, primary keys and required indexes and uniqueness on SQLite, PostgreSQL and MySQL.
- The Compose example uses a separate migration job and application role. Set `APP_DB_PASSWORD` as well as `PGPASSWORD`. The API exposes `/healthz` and `/readyz`.
- New projects pin Hayabusa and their Docker health check follows `PORT`.

### Changed

- **`session()` cookies are signed with a key of their own: everyone is signed out once.** A token made with `mw.sign(secret, {...})`, such as a password-reset link, was accepted as a session cookie when both used the same secret. `sign()` and `unsign()` are unchanged, so links already sent keep working, but `unsign(secret, session_cookie)` now returns `None`. During a rolling deploy, old and new servers do not accept each other's sessions.
- **PostgreSQL: `delete()` on a model needs the `UPDATE` privilege as well as `DELETE`**, because it now locks the rows it picks (see below).
- `c.req.parseBody()` answers 413 to a URL-encoded form of more than 10,000 fields. A 10 MB body of tiny fields held the worker for over a second and took 480 MB.

### Fixed

- MySQL shutdown error 1053 now raises `Unavailable` and discards the connection. The failed statement is never replayed.
- **`@threaded` requests of a worker could all hang until it was restarted.** When two pool threads finished at the same moment, neither woke the event loop, and no later one did either. Inline handlers kept answering, so the watchdog did not see it.
- **PostgreSQL: `update()` and `delete()` check their conditions again after waiting for another transaction.** `Product.where(Product.stock >= 1, id=pid).update(stock=Product.stock - 1)` could take the stock below zero when two requests ran it at once.
- **MySQL: `update()`, `delete()` and `save()` of the same row at the same time no longer deadlock.** Each took a shared lock on the row first and then waited for the other's. Updates that lock several rows in a different order can still deadlock.
- **Static files: extra slashes no longer pass middleware.** `/static/docs//private/x.txt` skipped middleware on `/static/docs/private/*`, and `/static/x.txt/` skipped middleware on exactly `/static/x.txt`. Both are 404 now.
- **`hayabusa new` writes a `.dockerignore`.** The image held `.env`, the development database and `.git`. Projects made earlier need one too: see [Docker](docs/deployment.md#docker).
- **A schema field with `min` or `max` answers 422** when a datetime or time has a UTC offset and the bound has none, or the reverse. It was a 500.
- **`cors()` with a list of origins sends `Vary: Origin` on every response**, so a cache cannot give an answer without CORS headers to an allowed origin.

## 0.4.0

### Changed

- **`app.use()` refuses a pattern that could never match.** Middleware patterns are `*`, an exact path or `"/prefix/*"`. A route parameter or an inner wildcard (`app.use("/users/:id/*", auth)`) was accepted and the middleware silently never ran; it now raises `ValueError` at startup.
- **`save()` raises `Model.NotFound` when the row was deleted since it was loaded.** It used to return as if the update had been written. Not on MySQL, which cannot tell a missing row from unchanged values.
- **A condition through a to-many relation gives each row once.** `Author.where(Author.books.price > 10)` returned an author once per matching book, so `.one()` raised `MultipleFound` and `limit()` pages repeated rows. No `.distinct()` is needed now. A query ordered by a column of the related table still repeats rows.

### Fixed

- **SQLite: `RenameTable` on a table that others reference.** The foreign keys of the other tables kept the old name, so every later insert into them failed with `no such table`, or the migration itself failed when they held rows.
- **`session()` keeps a change made before the handler raised.** A sign-in or sign-out followed by an `HTTPException` (or any error) sent no cookie.
- **Database connections that died while idle are replaced.** A connection idle for 30 seconds is checked before its next use, so a database restart, a failover or MySQL's `wait_timeout` no longer fails the next request on every idle connection.
- **MySQL: a connection lost during the commit after a statement** is closed and replaced. It used to stay on its thread and fail every later statement.
- **MySQL: an error whose text holds a word like `closed`** (from a value or a column name) is no longer taken for a lost connection. The driver's error number decides.
- **`db.close()` inside `db.transaction()` with `max_connections`** fails the rest of the block with `Unavailable`, as without a pool. The following statements used to run and commit one by one on a new connection.
- **SQLite: a second process that migrates at the same time** waits for the first (up to `MIGRATION_LOCK_WAIT`) and skips what it applied, instead of failing with `database is locked` after 5 seconds.

### Added

- `c.req.parseBody(multi=True)` gives every form field as a list of all its values, for checkboxes and multi-selects. Without it a repeated field keeps its last value, as before.
- `hayabusa makemigrations` prints a warning when the migration it wrote drops a table or a column.
- `python tests/test_app.py` passes from a checkout that is not installed.

## 0.3.2

### Security

- **`static()` is case-sensitive on macOS and Windows too.** On a filesystem that ignores letter case, `/static/PRIVATE/secret.txt` found `private/secret.txt` and skipped middleware scoped to `/static/private/*`. There every segment must now be spelled as on disk, or the request gets 404. On Windows this also refuses other spellings of the same file, such as a trailing dot or `::$DATA`. Linux is unchanged.

### Docs

- Install commands point at `github.com/alecbush/hayabusa`, not the old repository name.
- The README's WebSocket numbers say they are the fastest of three runs, and give the other two.

## 0.3.1

### Security

- **A client could crash a worker** by pipelining a large response and a `@threaded` request in one write, then not reading. When the connection was dropped (`write_timeout`, `max_buffered`, a reset, shutdown), closing the waiting request raised `TypeError` in the event loop, and the worker exited with every connection on it. Repeated, it kept the workers restarting.
- **`static()` no longer reads a backslash as a folder separator.** `/static/private\secret.txt` (or `%5C`) skipped middleware scoped to `/static/private/*` and served the file. A path with a backslash now gets 404.
- `c.cookie()` refuses a `path`, `domain` or `same_site` with `;` or a control character, so a value taken from the request cannot add attributes of its own.
- An uploaded file named `..` or `.` (sent as `a/..`) gets the filename `""`, so `os.path.join(folder, f.filename)` cannot name the parent folder.

### Fixed

- **The default database pool no longer outgrows PostgreSQL's connection limit on larger machines.** The default was 32 connections per worker, and the worker count defaults to the CPU count, so a 4-CPU server could open 128 against PostgreSQL's default limit of 100. The default is now 64 per server, split across its workers (2 workers: 32 each, as before; 4 workers: 16 each; at least 1 each). A `max_connections` you set is kept per worker.
- README: the ORM supports three databases, not five.
- A `c.push()` response whose client left before the response head was sent now calls `on_close`, so apps that keep a list of open channels forget it.
- With the Rust core installed, a float limit (`app.max_body = 50e6`) no longer stops the server from starting.

## 0.3.0

### Breaking

- **Supported databases are PostgreSQL, MySQL/MariaDB and SQLite.** SQL Server (`mssql://`, `sqlserver://`) and Oracle (`oracle://`) are removed, with `MSSQLDialect`, `OracleDialect` and the `mssql` and `oracle` extras. Their URLs raise `ValueError: unsupported database URL scheme`. The three that remain are tested on every change (CI runs the database suite on MySQL 8.4).

### Security

- **A multipart upload no longer holds a worker for seconds.** The `email` parser spent time on every line of the whole body: 10 MB of newlines took 3.9 s of CPU and held the interpreter lock, so every connection of the worker waited. The body is now split on its boundary, and only each part's header block is parsed: 0.1 s. `Content-Transfer-Encoding` on a part is no longer decoded (RFC 7578 forbids it; browsers never send it).
- A multipart form body of many tiny parts no longer stalls a worker for seconds: parts are counted before parsing.
- A chunked upload in tiny chunks no longer slows every other request on its worker: decoding resumes where it stopped instead of starting over on each read, and framing above twice `max_body` gets 413.
- `max_buffered` now counts every request body a worker holds, chunked ones and those under 1 MB included.
- A percent-encoded control character in the path (`/admin%0A`) gets 400. It used to match routes whose pattern ended before the newline, skip exact-path middleware, and forge log lines. Route patterns now end in `\Z`, not `$`.
- `c.body()` and `c.stream()` refuse a `content_type` with CR or LF instead of writing it into the response head.
- `cors()`, `csrf()` and `upgradeWebSocket()` given one origin as a string match it whole, not as a substring.
- `save()` cannot be pointed at another row: setting the primary key of a saved object raises `AttributeError`.
- `limit()` and `offset()` refuse negative numbers (`LIMIT -1` is no limit on SQLite and slipped past the guard on `delete()` and `update()`).
- `join(how=)` takes `JOIN`, `INNER JOIN`, `LEFT JOIN` or `LEFT OUTER JOIN` only.
- The GitHub Actions in the workflows are pinned to commit SHAs.
- Chunked trailers are capped at 8 KB in total. Many small trailer lines sent slowly used to cost 30 s of CPU on one worker, because each read parsed them all again.
- A multipart part with an unknown `charset` no longer answers 500.
- **A slow WebSocket or server-sent-events reader no longer costs a copy of its whole send queue per message.** The queue (up to `ws_max_pending`, 4 MB) was rebuilt on every frame and every partial send: about 1 ms per loop turn for each client near the cap, so a few dozen slow readers of a busy topic slowed the whole worker. It now grows and shrinks in place.
- **A chunked upload no longer costs time that grows with the square of its size.** Every read appended to the whole body received so far, so one 50 MB upload took 11 s of a worker's CPU, and a 9 MB one sent in 2 KB pieces took 1.8 s, against 0.1 s and 0.3 s now. The buffer now keeps only the unfinished chunk, and a chunk of known size is collected in pieces, as a Content-Length body is. Decoded chunks still count against `max_buffered`.
- Repeated `Cookie` headers, as some HTTP/2 proxies send them, are joined with `; `. They were joined with `, `, which merged two cookies into one value and broke the session cookie.
- **A WebSocket message still arriving counts against `max_buffered` and gets `request_timeout`**, as an upload does. A client sending the start of a large frame and then one byte now and then kept about 1 MB per connection forever, outside the budget. Over the budget it is closed with 1013, past the time limit with 1008. The count is also no longer pushed below zero when such a connection drops.
- A WebSocket message split into more than 1,024 fragments is refused (close code 1009). Empty fragments never counted toward `max_message`, so one client could make a worker's memory grow without end.
- Database connections are encrypted when the server offers TLS: PostgreSQL's `sslmode` now defaults to `prefer` (was `disable`). MySQL takes `ssl=1`, `sslca=` or `ssl=insecure`.
- `examples/chat`: sign-in hashes the password for unknown user names too, as its comment promised (the reply time told which names exist), and runs on the thread pool, so scrypt no longer stalls the worker.
- `Schema.parse()` and `Schema.partial()` answer 422, not 500 with a traceback, when a schema that contains itself is sent nested very deep.
- **A transaction left open cannot reach another request.** A `BEGIN` run by hand (`execute_raw("BEGIN")`, or on `db.connection()`) and never committed stayed open on the connection, so the next request that got it, on another thread with the shared pool or on the same thread, saw the uncommitted rows, waited on their locks, and could commit them. On PostgreSQL, SQLite and MySQL (PyMySQL) such a transaction is now rolled back when its connection goes back to the pool, and the statement raises `DbError`. The check reads the driver's transaction status: no round trip. [docs/database.md](docs/database.md) now shows per-request settings (`SET LOCAL`) for row-level security, which were already safe: 300 threads on 4 connections saw no row or setting of another.

### Changed

- **Hundreds of slow requests at once.** `threads` defaults to 512 per worker instead of 64, so two workers run 1,024 `@threaded` requests that wait on another service (an AI model, say) at the same time instead of 128. Idle threads cost about 20 KB each. On 1 CPU and 512 MB, 1,000 concurrent 10-second calls finished in 10.8 s using 117 MB; with 64 threads, 500 two-second calls took 10.2 s instead of 2.4 s.
- **Database connections are capped at 32 per process by default** (`max_connections`), instead of one per thread with no limit, so more threads do not mean more connections: 600 concurrent requests that query PostgreSQL and then wait 3 s used 64 connections on two workers. A thread keeps its connection between queries until another thread needs one, without taking a lock. `?max_connections=0` restores one connection per thread; SQLite keeps that by default.
- A pool thread that cannot start (out of memory, a process limit) no longer crashes the worker: it logs the error and keeps the threads it has.

### Fixed

- **A full thread pool no longer crashes the worker.** When every pool thread was busy for longer than `request_timeout`, the waiting `@threaded` request got 503 as designed, but once a thread reached it the worker raised `TypeError` and exited, dropping every request in flight on it. 200 concurrent 40-second upstream calls on 2 workers x 64 threads finished 2 of 200; now the 128 that had a thread finish and the other 72 get 503.
- A fork no longer frees the database connections of the parent's other threads in the child. Freeing one (psycopg's `PQfinish`) ended the parent's session on the socket it still used. The child now keeps every inherited connection, unclosed, as it already kept the forking thread's.
- A `Database` can be garbage collected: its fork hook held it, and its connections, forever.
- A datetime column compared with a `date` (`Ev.at >= date(2024, 1, 2)`) no longer raises `AttributeError` on SQLite and MySQL.
- SQLite: a naive datetime compared with a `tz=True` column is read as UTC, as PostgreSQL reads it. `==` and `<=` used to find no row, because the stored text ends in `+00:00`.
- SQLite: `AlterColumn` on a field that is no longer `unique` drops its unique index. The table rebuild used to make it again.
- `AlterColumn` on an `AutoField` that became `big=True` widens it: MySQL got `INT` without `AUTO_INCREMENT` (inserts then failed), PostgreSQL an unchanged type.
- `fn.avg()` of a Decimal column gives `Decimal("30")`, not `Decimal("3E+1")`, which reached JSON as `"3E+1"`.
- `fn.sum()` of a Bool column gives the number of true rows, not `True`.
- `limit(0)` is kept by `first()`, `one()`, `exists()` and `scalar()`; they used to read a row anyway.
- SQLite: `contains()`, `startswith()` and `endswith()` match case, as on PostgreSQL; the `i` variants still ignore it. On MySQL the column's collation decides (now documented).
- MySQL: a string column default with `\` is written as given; MySQL read the backslash as an escape.
- **PostgreSQL: a transaction whose block caught a database error committed nothing, silently.** It now raises `DbError`.
- **A connection lost inside a transaction** made the rest of the block run in autocommit on a new connection. Now every statement up to the end of the outermost block raises `Unavailable`. Errors whose text contains "closed" no longer count as a lost SQLite connection, and psycopg's own broken-connection flag counts on PostgreSQL.
- A failed `COMMIT` rolls back before it raises, instead of leaving the connection inside the transaction. Errors of `BEGIN`, `COMMIT` and savepoints are `DbError`s.
- SQLite transactions start with `BEGIN IMMEDIATE`, so a block that reads and then writes waits for another writer instead of failing at once with "database is locked".
- `migrate()` reads and creates the tables under the migration lock (one SQLite transaction on SQLite), so servers that start together no longer crash with "already exists". Opening a new SQLite file from several processes at once no longer fails on setting WAL mode.
- SQLite `AlterColumn` / `RebuildTable` refuses to run when the table has columns the model lacks, instead of deleting them, and keeps indexes made by `AddIndex` or `RunSQL`.
- PostgreSQL `AlterColumn`: a shorter `max_length` is refused when values are longer, not cut down.
- `AlterColumn` of a foreign key makes its `on_delete` what the model says, on every database (it was ignored on MySQL).
- SQLite: `migrate()` adds a unique column (as a column plus a unique index; `ADD COLUMN ... UNIQUE` is refused by SQLite), and `DropColumn` drops a unique, foreign key or indexed column (by rebuilding the table where SQLite refuses). Table rebuilds keep the `AUTOINCREMENT` counter, so keys of deleted rows are not handed out again.
- **Windows: a worker could freeze inside `accept()`** when another worker took the connection first, until the master killed it and its clients were reset. Spawned workers (Windows) now accept under a shared lock, after checking that a connection is waiting; a lock that stays busy for 0.5 s (a worker killed holding it) is skipped for a minute, then tried again.
- **Migrations run without `query_timeout`.** On MySQL a migration over 10 s (an index on a large table) was cut off by the client while the server finished it unrecorded, so every re-run failed; on the other databases it could never succeed.
- `c.redirect()` percent-encodes non-ASCII characters (a path or query from the request gave a 500, or a raw Latin-1 byte).
- `add()` and `set()` of a many-to-many relation no longer raise `Conflict` when another request linked the same pair at the same moment.
- MySQL with mysqlclient (not pymysql) gets no `query_timeout`: it could not be lifted for migrations, so a long one was again cut off and left unrecorded.
- A migration name ending in `\` no longer writes a file that does not compile.
- `query_timeout` (default 10 s) now applies to MySQL too, so a stuck query or a connection a firewall dropped no longer holds a thread forever. Set `query_timeout=0` for the old behaviour.
- `diff()` and `hayabusa migrate check` report foreign key columns that have no constraint, as `"missing_foreign_keys"`.
- `publish()` with a topic over 65,535 bytes raises `ValueError` at once, not `OverflowError` later on the loop. `ws.close()` no longer cuts a long reason inside a UTF-8 character.
- **MySQL: foreign keys were never created.** MySQL before 9.0 parses `REFERENCES` written in a column definition and ignores it, so no row was checked and `on_delete` did nothing (MariaDB honours it). Tables and added columns now get a table-level `FOREIGN KEY`. Tables made on MySQL by earlier versions still have none: add them with `ALTER TABLE child ADD FOREIGN KEY (col) REFERENCES parent (id) ON DELETE ...` once orphan rows are fixed.
- SQLite table rebuilds (`AlterColumn`, `RebuildTable`, `DropColumn` of a unique or foreign key column) keep the table's triggers, which `DROP TABLE` used to delete silently, and work when a view uses the table (the rename failed with "error in view").
- The SQLite rebuild of `DropColumn` reads table definitions with `--` and `/* */` comments correctly.
- `c.push()`: a `send()` racing a `close()` on another thread can no longer put data after the end of the response.
- `upgrade(dry_run=True)`, `downgrade(dry_run=True)` and `hayabusa migrate check` no longer create the `orm_migrations` table.
- A database error is a `Conflict` only when the driver says it is a constraint violation (`IntegrityError`), not whenever its text mentions "constraint" or "unique".
- With `max_connections`, a thread whose connection dropped inside `db.transaction()` reconnects in its own reserved place instead of waiting `pool_timeout` for itself.
- `upgrade()` and `downgrade()` inside `db.transaction()` on SQLite raise: there SQLite cannot turn foreign keys off, and a table rebuild deleted the rows that referenced the table.
- Index names over 30 characters end in a hash instead of being cut, so two long names no longer collide. `DropColumn` drops both the new and the old name. For an index made by an earlier version with a long name, pass `name=` to `DropIndex`.
- Relations of an unsaved object (`Author().books`) raise instead of matching every row whose key is NULL.
- `~col.in_([..., None])` and `col.in_([..., None])` treat `None` as `IS NULL`.
- `include()` loads related rows 1000 keys at a time, under every database's parameter limit.
- A failed `insert()` leaves its objects unsaved, without keys.
- The cached SQL of a query shape no longer skips the check that a column belongs to the queried model.
- A decimal with too many digits (`"1e30"`) is a `ValidationError`, not `decimal.InvalidOperation`. A deeply nested JSON body is a 400, not a 500. On SQLite, a date given as text in `where()` and a `Decimal` in a computed expression work.
- A literal `%` in SQL works on MySQL, with or without parameters (`LIKE 'a%' AND id = :id`).
- The pub/sub relay between workers takes messages up to 200 KB (it was 512 KB, more than one datagram on a stock Linux kernel, so larger ones were lost without a word). A message the relay cannot take is logged.

### Performance

- A request tries only the dynamic routes whose first path segment can match it (`/users/:id` is tried for `/users/...` only). Finding the last of 500 routes took 57 µs per request, and now takes about 1 µs. Routes are still tried in the order they were added.
- The middleware of a dynamic route is worked out once, when the app starts, wherever its pattern decides it. Every request used to check every `app.use()` pattern: 10 µs per request with 50 of them, now under 1 µs.
- Static files over 256 KB stream from the thread pool. Until now, files up to 4 MB were read on the event loop: while 6 clients downloaded a 3 MB file, other requests on the worker waited 21 ms (median), and now wait 0.5 ms, with the same download rate. Single-range bodies are read without extra copies.
- `c.json()` remembers how to convert each type of value it has met (dates, `Decimal`, `UUID`, bytes): 20 rows, each with a datetime and a Decimal, take 27 µs instead of 43 µs.
- Model queries that differ only in `limit()` / `offset()` share their compiled SQL. Every page was a shape of its own, so paging through a table recompiled each query and kept emptying the cache.
- A `@threaded` handler that finishes while other results wait for the loop no longer wakes it once more: about 40% more `@threaded` requests per second on one worker.
- `secure_headers()` checks and encodes its headers once, when it is created, instead of on every request: about 2.5 µs less per request. An invalid `csp` now raises `ValueError` there, not a 500 on every request.

### Added

- `c.push()`: a response the app writes to from any thread (`send()`, `close()`, `on_close`), for server-sent events and other long streams. It holds no pool thread while open, unlike a `c.stream()` generator.
- `tests/test_db.py` runs its suite on MySQL when `HAYABUSA_TEST_MYSQL` holds a database URL.

### Docs

- A `c.stream()` generator holds one pool thread while it waits: each open server-sent-events stream uses one of `threads`. Use `c.push()` for many open streams.

## 0.2.0

### Breaking

- **`hayabusa.orm` is now `hayabusa.db`**, and its API changed with it. There are no aliases for the old names.
  - Models declare fields by annotation: `title: str = col(max_length=200)`, `author: Author = ref(...)`, `tags: list[Tag] = many(...)`. A 64-bit key is `id = AutoField(big=True)`.
  - Conditions are column objects: `Book.where(Book.price < 20)`. `price__lt=...` lookups, `Q` and `F` are gone; `where(price=20)` stays as equality.
  - One immutable `Query` type for models and tables. `db.select()` is replaced by `Book.where(...)` and `db.table("books")`; an update or delete without a condition raises unless you call `.all_rows()`.
  - Removed: `get_or_create` (use `upsert` with `update=()`), `bulk_create`, `values_list`, slicing and `update_fields`.
  - `save()` writes only the changed columns. A relation raises `NotLoaded` until you ask for it with `.include()` or `.lazy()`. `upsert` checks that its conflict key is the primary key or a unique constraint.
  - Errors form one tree under `DbError` (`NotFound`, `MultipleFound`, `Conflict`, `Unavailable`, `NotLoaded`, `PreconditionFailed`, `ValidationError`).
  - `db.bind(*models)` takes the models as arguments.
- Template output is escaped by a function named `_e`, and the JSON filter now uses `_ejson` instead of the attribute `_e.json`. Both names are reserved for template values.

### Added

- Native SQL: `db.sql(...)` with `.all`, `.first`, `.one`, `.scalar`, `.run`, `.as_(Model)`; `db.connection()`.
- Subqueries in `in_()`.
- `hayabusa skill` installs the packaged agent skill, and new projects get it.
- The Rust core provides `unmask()` for WebSocket frames (7 times faster) and `escape()` for template output (renders the benchmark template in 5.6 µs instead of 7.5). A core without them still works; the Python versions run instead.
- `bench/python/limit.py` measures the most requests per second the benchmark can count and how close Hayabusa comes.

### Faster

- HTTP, Rust core: plain text 163,000 → 225,000 requests per second, JSON 128,000 → 193,000, template 55,000 → 78,000. Pure Python: 96,000 → 109,000, 79,000 → 103,000, 45,000 → 51,000. A shorter request path, a JSON encoder built once, and templates compiled to functions.

### Fixed

- **`workers=2` or more crashed at startup on macOS** (`Protocol not supported`): macOS defines `SOCK_SEQPACKET` but refuses it on Unix sockets. The relay between workers now falls back to the stream version that Windows uses.
- A worker whose handler blocks prints every thread's stack before the watchdog kills it, and workers exit when the master has died.

### Known issues

- **Windows: a worker can stall in `accept()`.** With spawned workers sharing one listening socket, a worker's `accept()` sometimes blocks instead of raising `BlockingIOError`. Its loop then stops until the watchdog kills it, and the connections it held are reset. It shows up as an intermittent failure of `test_threaded_handlers_do_not_block_the_worker` in CI (about one run in two) and is not new in this release. Linux and macOS fork their workers and are not affected.

## 0.1.0

First release.
