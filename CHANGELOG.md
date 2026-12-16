# Changelog

## Unreleased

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
- A SQL Server password or user name with `;`, `=` or `}` no longer breaks (or adds to) the ODBC connection string.
- The GitHub Actions in the workflows are pinned to commit SHAs.
- Chunked trailers are capped at 8 KB in total. Many small trailer lines sent slowly used to cost 30 s of CPU on one worker, because each read parsed them all again.
- A multipart part with an unknown `charset` no longer answers 500.
- **A slow WebSocket or server-sent-events reader no longer costs a copy of its whole send queue per message.** The queue (up to `ws_max_pending`, 4 MB) was rebuilt on every frame and every partial send: about 1 ms per loop turn for each client near the cap, so a few dozen slow readers of a busy topic slowed the whole worker. It now grows and shrinks in place.
- **A chunked upload no longer costs time that grows with the square of its size.** Every read appended to the whole body received so far, so one 50 MB upload took 11 s of a worker's CPU, and a 9 MB one sent in 2 KB pieces took 1.8 s, against 0.1 s and 0.3 s now. The buffer now keeps only the unfinished chunk, and a chunk of known size is collected in pieces, as a Content-Length body is. Decoded chunks still count against `max_buffered`.
- Repeated `Cookie` headers, as some HTTP/2 proxies send them, are joined with `; `. They were joined with `, `, which merged two cookies into one value and broke the session cookie.
- **A WebSocket message still arriving counts against `max_buffered` and gets `request_timeout`**, as an upload does. A client sending the start of a large frame and then one byte now and then kept about 1 MB per connection forever, outside the budget. Over the budget it is closed with 1013, past the time limit with 1008. The count is also no longer pushed below zero when such a connection drops.
- A WebSocket message split into more than 1,024 fragments is refused (close code 1009). Empty fragments never counted toward `max_message`, so one client could make a worker's memory grow without end.
- Database connections are encrypted when the server offers TLS: PostgreSQL's `sslmode` now defaults to `prefer` (was `disable`). MySQL takes `ssl=1`, `sslca=` or `ssl=insecure`; Oracle takes `ssl=1` (TCPS).
- `examples/chat`: sign-in hashes the password for unknown user names too, as its comment promised (the reply time told which names exist), and runs on the thread pool, so scrypt no longer stalls the worker.
- `Schema.parse()` and `Schema.partial()` answer 422, not 500 with a traceback, when a schema that contains itself is sent nested very deep.

### Changed

- **Hundreds of slow requests at once.** `threads` defaults to 512 per worker instead of 64, so two workers run 1,024 `@threaded` requests that wait on another service (an AI model, say) at the same time instead of 128. Idle threads cost about 20 KB each. On 1 CPU and 512 MB, 1,000 concurrent 10-second calls finished in 10.8 s using 117 MB; with 64 threads, 500 two-second calls took 10.2 s instead of 2.4 s.
- **Database connections are capped at 32 per process by default** (`max_connections`), instead of one per thread with no limit, so more threads do not mean more connections: 600 concurrent requests that query PostgreSQL and then wait 3 s used 64 connections on two workers. A thread keeps its connection between queries until another thread needs one, without taking a lock. `?max_connections=0` restores one connection per thread; SQLite keeps that by default.
- A pool thread that cannot start (out of memory, a process limit) no longer crashes the worker: it logs the error and keeps the threads it has.

### Fixed

- **A full thread pool no longer crashes the worker.** When every pool thread was busy for longer than `request_timeout`, the waiting `@threaded` request got 503 as designed, but once a thread reached it the worker raised `TypeError` and exited, dropping every request in flight on it. 200 concurrent 40-second upstream calls on 2 workers x 64 threads finished 2 of 200; now the 128 that had a thread finish and the other 72 get 503.
- A fork no longer frees the database connections of the parent's other threads in the child. Freeing one (psycopg's `PQfinish`) ended the parent's session on the socket it still used. The child now keeps every inherited connection, unclosed, as it already kept the forking thread's.
- A `Database` can be garbage collected: its fork hook held it, and its connections, forever.
- A datetime column compared with a `date` (`Ev.at >= date(2024, 1, 2)`) no longer raises `AttributeError` on SQLite, MySQL and Oracle.
- SQLite: a naive datetime compared with a `tz=True` column is read as UTC, as PostgreSQL reads it. `==` and `<=` used to find no row, because the stored text ends in `+00:00`.
- SQLite: `AlterColumn` on a field that is no longer `unique` drops its unique index. The table rebuild used to make it again.
- `AlterColumn` on an `AutoField` that became `big=True` widens it: MySQL got `INT` without `AUTO_INCREMENT` (inserts then failed), PostgreSQL and Oracle an unchanged type. SQL Server refuses it with a message (write it with `RunSQL`).
- `fn.avg()` of a Decimal column gives `Decimal("30")`, not `Decimal("3E+1")`, which reached JSON as `"3E+1"`.
- `fn.sum()` of a Bool column gives the number of true rows, not `True`.
- `limit(0)` is kept by `first()`, `one()`, `exists()` and `scalar()`; they used to read a row anyway.
- SQLite: `contains()`, `startswith()` and `endswith()` match case, as on PostgreSQL and Oracle; the `i` variants still ignore it. On MySQL and SQL Server the column's collation decides (now documented).
- MySQL: a string column default with `\` is written as given; MySQL read the backslash as an escape.
- **PostgreSQL: a transaction whose block caught a database error committed nothing, silently.** It now raises `DbError`.
- **A connection lost inside a transaction** made the rest of the block run in autocommit on a new connection. Now every statement up to the end of the outermost block raises `Unavailable`. Errors whose text contains "closed" no longer count as a lost SQLite connection, and psycopg's own broken-connection flag counts on PostgreSQL.
- A failed `COMMIT` rolls back before it raises, instead of leaving the connection inside the transaction. Errors of `BEGIN`, `COMMIT` and savepoints are `DbError`s.
- SQLite transactions start with `BEGIN IMMEDIATE`, so a block that reads and then writes waits for another writer instead of failing at once with "database is locked".
- `migrate()` reads and creates the tables under the migration lock (one SQLite transaction on SQLite), so servers that start together no longer crash with "already exists". Opening a new SQLite file from several processes at once no longer fails on setting WAL mode.
- SQLite `AlterColumn` / `RebuildTable` refuses to run when the table has columns the model lacks, instead of deleting them, and keeps indexes made by `AddIndex` or `RunSQL`.
- PostgreSQL `AlterColumn`: a shorter `max_length` is refused when values are longer, not cut down.
- `AlterColumn` of a foreign key makes its `on_delete` what the model says, on every database (it was ignored on MySQL, SQL Server and Oracle).
- SQLite: `migrate()` adds a unique column (as a column plus a unique index; `ADD COLUMN ... UNIQUE` is refused by SQLite), and `DropColumn` drops a unique, foreign key or indexed column (by rebuilding the table where SQLite refuses). Table rebuilds keep the `AUTOINCREMENT` counter, so keys of deleted rows are not handed out again.
- **Windows: a worker could freeze inside `accept()`** when another worker took the connection first, until the master killed it and its clients were reset. Spawned workers (Windows) now accept under a shared lock, after checking that a connection is waiting; a lock that stays busy for 0.5 s (a worker killed holding it) is skipped for a minute, then tried again.
- **Migrations run without `query_timeout`.** On MySQL a migration over 10 s (an index on a large table) was cut off by the client while the server finished it unrecorded, so every re-run failed; on the other databases it could never succeed.
- `c.redirect()` percent-encodes non-ASCII characters (a path or query from the request gave a 500, or a raw Latin-1 byte).
- `add()` and `set()` of a many-to-many relation no longer raise `Conflict` when another request linked the same pair at the same moment.
- SQL Server: a `query_timeout` under 1 s is rounded up to 1 s; it used to turn the limit off.
- MySQL with mysqlclient (not pymysql) gets no `query_timeout`: it could not be lifted for migrations, so a long one was again cut off and left unrecorded.
- Oracle: date text that is not ISO 8601 raises `DbError`, not `ValueError`. A migration name ending in `\` no longer writes a file that does not compile.
- `query_timeout` (default 10 s) now applies to MySQL, SQL Server and Oracle too, so a stuck query or a connection a firewall dropped no longer holds a thread forever. Set `query_timeout=0` for the old behaviour.
- `diff()` and `hayabusa migrate check` report foreign key columns that have no constraint, as `"missing_foreign_keys"`.
- `publish()` with a topic over 65,535 bytes raises `ValueError` at once, not `OverflowError` later on the loop. `ws.close()` no longer cuts a long reason inside a UTF-8 character.
- **MySQL: foreign keys were never created.** MySQL before 9.0 parses `REFERENCES` written in a column definition and ignores it, so no row was checked and `on_delete` did nothing (MariaDB honours it). Tables and added columns now get a table-level `FOREIGN KEY`. Tables made on MySQL by earlier versions still have none: add them with `ALTER TABLE child ADD FOREIGN KEY (col) REFERENCES parent (id) ON DELETE ...` once orphan rows are fixed.
- **SQL Server and Oracle stored a datetime in another time zone as if it were UTC** (`12:00+02:00` saved as `12:00` UTC), and filters compared it the same way. It is now converted to UTC first, as on MySQL.
- SQLite table rebuilds (`AlterColumn`, `RebuildTable`, `DropColumn` of a unique or foreign key column) keep the table's triggers, which `DROP TABLE` used to delete silently, and work when a view uses the table (the rename failed with "error in view").
- SQL Server `AlterColumn` keeps `DESC`, `INCLUDE` and the filter of the indexes it makes again.
- The SQLite rebuild of `DropColumn` reads table definitions with `--` and `/* */` comments correctly.
- `c.push()`: a `send()` racing a `close()` on another thread can no longer put data after the end of the response.
- `upgrade(dry_run=True)`, `downgrade(dry_run=True)` and `hayabusa migrate check` no longer create the `orm_migrations` table.
- SQL Server, found by running the test suite against it: `DATETIMEOFFSET` columns can be read; the migration lock no longer leaves `NOCOUNT` on (every row count read -1 afterwards); `count()` of a limited query works; `AlterColumn` of an indexed column drops and re-creates its indexes; `Model.upsert` with an explicit key works; `contains("[x]")` matches the brackets literally; `RESTRICT` is created as `NO ACTION`, which SQL Server knows.
- Oracle, found the same way: datetimes keep their fraction of a second (they were bound as `DATE`); a date given as text in `where()` works; `AlterColumn` that keeps a column's nullability no longer fails with ORA-01451.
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
- `tests/test_db.py` runs its suite on MySQL, SQL Server and Oracle when `HAYABUSA_TEST_MYSQL`, `HAYABUSA_TEST_MSSQL` or `HAYABUSA_TEST_ORACLE` holds a database URL.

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
