# Changelog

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

- **Windows: a worker can stall in `accept()`.** With spawned workers sharing one listening socket, a worker's `accept()` sometimes blocks instead of raising `BlockingIOError`. Its loop then stops until the watchdog kills it, and the connections it held are reset. It shows up as an intermittent failure of `test_threaded_handlers_do_not_block_the_worker` in CI (about one run in three) and is not new in this release. Linux and macOS fork their workers and are not affected.

## 0.1.0

First release.
