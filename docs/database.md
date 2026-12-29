# Database

`Database` is one database: its URL, its connections, native SQL, queries on tables by name, and transactions. Models read and write through the database they are bound to (see [Models](models.md)).

Supported databases: **PostgreSQL**, **MySQL** (and MariaDB) and **SQLite**. Each change is tested against all three.

```python
from hayabusa.db import Database, fn, ident, sql

db = Database("postgresql://app:secret@db.internal/app?sslmode=verify-full")

books = db.table("books b")
rows = (books.join("authors a", on="a.id = b.author_id")
        .where(books["price"] < 20)
        .select("a.name", n=fn.count())
        .order("-n")
        .all())                                      # [{"name": "Ann", "n": 3}, ...]

with db.transaction():
    stock = db.table("stock")
    stock.where(stock["qty"] > 0, sku="A1").update(qty=ident("qty") - 1)
    db.table("orders").insert(sku="A1", qty=1)

db.sql("SELECT title FROM books WHERE price < :max", max=20).all()
```

Contents: [Connecting](#connecting) · [Binding models](#binding-models) · [Queries on tables](#queries-on-tables) · [Native SQL](#native-sql) · [Transactions](#transactions) · [Connections, threads and processes](#connections-threads-and-processes) · [Errors](#errors)

## Connecting

```python
db = Database(url, **options)
```

Creating a `Database` does not connect. Each thread opens its own connection on its first query. Create `Database` objects once, at import time.

| Database | URL | Extra package |
|---|---|---|
| SQLite | `sqlite:///app.db` (relative to the current directory), `sqlite:////var/data/app.db` (absolute) | none |
| PostgreSQL | `postgresql://user:password@host:5432/dbname?sslmode=verify-full` (or `postgres://`) | `psycopg[binary]` 3.2 or newer |
| MySQL, MariaDB | `mysql://user:password@host:3306/dbname` (or `mariadb://`) | `pymysql` (or `mysqlclient`) |

- A `+driver` suffix is ignored: `postgresql+psycopg://...` is `postgresql://...`.
- User names and passwords are percent-decoded: write `p%40ss` for `p@ss`.
- Missing parts default to host `127.0.0.1` and the database's usual port. PostgreSQL also defaults to user and database `postgres`.
- An unknown scheme raises `ValueError` when the `Database` is created.
- SQLite needs version 3.35 or newer. `sqlite://` and `sqlite:///:memory:` give every thread its own empty database, so use a file.

### Options

Give options as URL query parameters (`?max_connections=10`) or as keyword arguments, which win over the URL. Unknown options are ignored.

| Option | Database | Default | Meaning |
|---|---|---|---|
| `max_connections` | all | 64 ÷ workers (at least 1), SQLite `0` | Most connections one process opens. `0`: one per thread that queries, no limit. See [Connections](#connections-threads-and-processes). |
| `pool_timeout` | all | `5` | Seconds to wait for a free connection when all `max_connections` are busy, then `Unavailable`. |
| `timeout` | SQLite | `5` | Seconds a statement waits for another connection's lock. |
| `journal_mode` | SQLite | `"wal"` | `"wal"` sets WAL mode, any other value `DELETE`; `journal_mode=""` leaves it alone. |
| `connect_timeout` | PostgreSQL, MySQL | `5` | Seconds to wait for a connection (at least 2 on PostgreSQL). |
| `query_timeout` | PostgreSQL, MySQL | `10` | A statement that runs longer fails, so a stuck query or a silently dropped connection cannot hold a thread forever. `0` disables it. Migrations (`migrate()`, `upgrade()`, `downgrade()`) run without it. PostgreSQL: `statement_timeout` and the TCP keepalive time. MySQL: pymysql's read and write timeouts (none with mysqlclient). |
| `sslmode` | PostgreSQL | `"prefer"` | `disable`, `prefer`, `require`, `verify-ca`, `verify-full`. `prefer` encrypts when the server offers TLS but checks nothing: use `verify-full` across any network you do not control. |
| `ssl`, `sslca` | MySQL | off | `ssl=1`: TLS, the server's certificate and name checked against the system CAs. `sslca=/path/ca.pem`: checked against that CA. `ssl=insecure`: TLS without checks. Needs `pymysql`. |
| `sslrootcert` | PostgreSQL | system CAs with `verify-full` | A CA file to check the server's certificate against. |

There are no options for isolation level, statement caching or retries.

### Attributes

| Attribute | Value |
|---|---|
| `db.url` | The URL as given. |
| `db.scheme` | The URL scheme without `+driver`. |
| `db.options` | URL query parameters merged with keyword options. |
| `db.dialect.name` | `"sqlite"`, `"postgresql"` or `"mysql"`. |
| `db.models` | The models passed to `bind()`, in order. |

## Binding models

```python
db.bind(Author, Tag, Book)
```

`bind()` makes each model, and the link tables of its many-to-many relations, read and write through `db`. A model uses one database at a time: binding it again moves it. Bind once at startup, after the models are defined. A query on a model that is not bound raises `RuntimeError("Book is not bound to a database: call db.bind(Book)")`.

Binding is explicit on purpose: a model can be imported, tested and migrated without a connection, and which database it uses is one visible line.

To use several databases, bind each group of models to its own `Database`. For one query on another database, name it: `Book.using(replica).where(...)`, `book.save(db=archive)`.

## Queries on tables

`db.table(name)` starts a query on a table by its name. It is the same [`Query`](models.md#queries) that `Book.where(...)` returns, with the same methods; the differences are that columns are named by strings and rows come back as dicts. Use it for reports, joins that the models do not describe, and tables that have no model.

```python
books = db.table("books")
books.where(author_id=7).order("title").all()                 # [{"id": 1, "title": "Go", ...}, ...]
books.where(books["price"] < 20).select("title", "price").first()
books.where(id=7).update(price=0)                             # 1
```

Every method that narrows a query returns a new one and leaves the old one unchanged, so a half-built query can be reused. Nothing reaches the database until a call that asks for rows or writes.

### Names

Table queries take names, never SQL text:

| Form | Example | SQL (PostgreSQL) |
|---|---|---|
| column | `"title"` | `"title"` |
| table.column | `"b.title"` | `"b"."title"` |
| all columns | `"*"`, `"b.*"` | `*`, `"b".*` |
| with an alias | `"b.title AS t"`, `"b.title t"` | `"b"."title" "t"` |
| table with an alias | `"books b"`, `"books AS b"` | `"books" "b"` |
| schema.table | `"public.books"` | `"public"."books"` |

Names are checked and quoted, and a name that is not one of these forms raises `ValueError`. Values are always sent as bound parameters. Together this means a table query cannot be changed by user input. For anything a name cannot say, put in a [`sql(...)` fragment](#fragments).

Quoted names keep their case. On PostgreSQL a table created without quotes (`CREATE TABLE Books`) is stored as `books`; name it as it is stored.

### Columns in conditions

A condition needs a column object. There are three ways to get one:

```python
books = db.table("books b")
books["price"] < 20                    # a column of this table query: "b"."price"
ident("a.name") == "Ann"               # any name, checked and quoted
books.where(author_id=7, active=True)  # name=value: equalities on plain column names
```

Column objects compare, combine and compute exactly as model columns do; the operators are listed under [Conditions](models.md#conditions):

```python
books.where((books["price"] < 10) | books["title"].startswith("Go"), ~(books["author_id"] == 3))
db.table("products").where(ident("stock") < ident("reorder_level"))
```

### Building and running

| Method | Effect |
|---|---|
| `.where(*conditions, **equal)` | Keep rows where every condition holds. Calls add up. |
| `.join(table, on=...)`, `.left_join(table, on=...)` | `on` is `"a.id = b.author_id"` (two column names), or any condition. `table` is a name or another table query. |
| `.select(*columns, **named)` | The columns to return; without it, `*`. A keyword names a computed column: `n=fn.count()`. |
| `.group(*columns)` | `GROUP BY`. Not needed when it is simply the columns of `select()` that are not aggregates. |
| `.having(*conditions)` | Conditions on the groups: `having(fn.count() > 1)`. |
| `.order(*keys)` | Names, with `-` first for descending, or column objects. Replaces earlier ordering. |
| `.limit(n)`, `.offset(n)`, `.distinct()` | |

| Method | Returns |
|---|---|
| `.all()`, `for row in q` | Every row, as a list of dicts. |
| `.first()` | The first row, or `None`. |
| `.one()` | The only row. None raises `NotFound`, more than one `MultipleFound`. |
| `.scalar()` | The first column of the first row, or `None`. |
| `.count()`, `.exists()` | How many rows, and whether there is any. |
| `.sql()` | `(sql, params)`: the statement it would run, for debugging. |

Dict keys are the column names the database reports: the column name, or its alias. Two result columns with the same name raise `ValueError`, which happens with `*` over a join; select the columns you want, or alias the clashing one.

```python
authors = db.table("authors a")
db.table("books b").left_join(authors, on=authors["id"] == ident("b.author_id")) \
    .where(authors["name"].icontains("ann")) \
    .select("b.title", "a.name AS author") \
    .order("b.title").limit(20).all()
# [{"title": "Go", "author": "Ann"}, ...]

db.table("books b").join("authors a", on="a.id = b.author_id") \
    .select("a.name", books=fn.count(), total=fn.sum(ident("b.price"))) \
    .having(fn.count() >= 2).order("-total").all()
# [{"name": "Ann", "books": 2, "total": 42.5}]             a computed column is as the driver gives it
```

`fn.<name>(...)` is the SQL function of that name: `fn.count()`, `fn.sum(x)`, `fn.avg(x)`, `fn.min(x)`, `fn.max(x)`, `fn.lower(x)`, `fn.coalesce(x, 0)` and whatever else the database has. `fn.count(x, distinct=True)` is `COUNT(DISTINCT x)`. A function in `select()` needs a name.

### Writing

```python
tags = db.table("tags")
tags.insert({"name": "python"}, {"name": "web"})                  # 2: one dict per row, in one transaction
tags.insert(name="rust")                                          # 1
tags.where(name="web").update(name="www")                         # rows changed
tags.where(ident("name").startswith("x")).delete()                # rows deleted
tags.upsert({"name": "python"}, conflict=["name"], update=())     # insert, or keep the row that is there
```

| Method | Effect |
|---|---|
| `.insert(*rows, **row)` | Insert dicts, and one more row from keywords. Returns the number of rows written. It does not return the new keys: use a model for that. |
| `.update(values=None, **more)` | Set columns on the rows the query matches. Values may compute: `qty=ident("qty") - 1`. |
| `.delete()` | Delete the rows the query matches. |
| `.upsert(values, conflict=[...], update=None)` | One statement: insert the row, or update the row that already has these `conflict` values. See [Upsert](#upsert). |

A write is the final call: there is nothing to forget to run. `update()` and `delete()` on a query without a condition raise `ValueError`, so a missing `where` cannot empty a table. To mean every row, say so: `tags.all_rows().delete()`. A table write takes `where()` only: with `limit()`, `join()` or `select()` it raises `TypeError`.

### Upsert

```python
stock = db.table("stock")
stock.upsert({"sku": "A1", "qty": 5}, conflict=["sku"])                        # set qty on a match
stock.upsert({"sku": "A1", "qty": 5, "note": "x"}, conflict=["sku"], update=["qty"])
```

| `update=` | On a match |
|---|---|
| `None` (default) | every column given, except the conflict columns |
| a list of names | only those columns |
| `()` | nothing: the existing row is kept, and no error is raised |

The conflict columns need a unique constraint or unique index. The SQL depends on the database:

| Database | Statement | Notes |
|---|---|---|
| PostgreSQL, SQLite | `INSERT ... ON CONFLICT (cols) DO UPDATE SET ...` / `DO NOTHING` | Raises `DbError` if the columns are not unique. |
| MySQL, MariaDB | `INSERT ... ON DUPLICATE KEY UPDATE ...` | Matches on **any** unique key of the table, not only the given columns. An updated row counts as 2 in the row count. |

A table query cannot check that the conflict columns are a unique key. [`Model.upsert`](models.md#upsert) does check, validates the row, and returns it.

### Values and types

When a model is bound to this database on the table, a table query uses that model's column types: a `Decimal`, `UUID`, `date` or JSON value goes in and comes back exactly as it would through the model, on every database.

```python
db.table("books").where(id=7).one()["price"]                          # Decimal("12.50"), as Book.get(7).price
db.table("books").where(isbn=some_uuid).update(tags=["a", "b"])       # stored as the model stores them
```

- In a join, a column name that two of the tables share is left as the driver gives it.
- A table no bound model describes is untyped: values go to the driver as they are, and results are the driver's. On SQLite that means dates and datetimes as text and decimals as numbers; pass JSON as text.
- A model instance as a value stands for its primary key: `where(author_id=ann)`.

## Native SQL

`db.sql(text, **params)` is a statement written by hand, with `:name` parameters. It runs when you call one of its run methods, and it can run more than once.

```python
q = db.sql("SELECT id, title FROM books WHERE author_id = :author AND price < :max", author=ann, max=20)
q.all()        # [{"id": 1, "title": "Go"}, {"id": 3, "title": "Zig"}]     every row, as a dict
q.first()      # {"id": 1, "title": "Go"}                                   the first row, or None
q.one()        # the only row; NotFound or MultipleFound otherwise
db.sql("SELECT COUNT(*) FROM books WHERE price < :max", max=20).scalar()    # 2
db.sql("DELETE FROM books WHERE id IN (:ids)", ids=[3, 4, 5]).run()         # 3: the rows changed
```

| Method | Returns |
|---|---|
| `.all()`, `for row in q` | Every row, as a list of dicts. |
| `.first()` | The first row, or `None`. |
| `.one()` | The only row. None raises `NotFound`, more than one `MultipleFound`. |
| `.scalar()` | The only column of the first row, or `None`. A result without exactly one column raises `ValueError`. |
| `.run()` | The driver's row count, for statements that return no rows: rows changed, or `-1` for DDL on SQLite. |
| `.as_(Model)` | The same statement, giving model instances. See below. |
| `.sql()` | `(sql, params)` as the database gets them. |

Parameters:

- Every value is sent as a bound parameter, never pasted into the SQL.
- A model instance stands for its primary key (`author=ann`).
- A list or tuple expands to one parameter per item, for `IN (:ids)`. An empty list raises `ValueError`.
- A table or column name cannot be a bound parameter. When one comes from a variable, pass `ident(name)`: it is checked (letters, digits, `_` and dots only) and quoted. `db.sql("SELECT * FROM :t ORDER BY :c", t=ident(table), c=ident(column))`.
- A `sql(...)` fragment or a model column as a parameter is put in as SQL.
- A name in the SQL without a value, or a value whose name is not in the SQL, raises `ValueError`.
- `:name` inside a quoted string is left alone, and so are PostgreSQL casts (`price::text`).
- The style is the same on every database. The driver's own placeholders (`?`, `$1`, `%s`) are not used.

Never build the text with an f-string or `%` from request data: `db.sql(f"... {name}")` arrives as plain text and is open to injection. Use a parameter.

Results:

- Dict keys are the names the database reports. Alias computed and clashing columns (`COUNT(*) AS n`). Two columns with the same name raise `ValueError`.
- Values are the driver's, not converted, unless you map the rows to a model.

### Rows as models

```python
cheap = db.sql("SELECT * FROM books WHERE price < :max ORDER BY price", max=20).as_(Book).all()
cheap[0].price                    # Decimal, converted as in any model query
cheap[0].title = "Sale"
cheap[0].save()                   # a loaded row like any other
```

`.as_(Book)` matches result columns to the model's columns by name and converts the values. A column the model does not have raises `ValueError`. A row that selects only some columns has only those attributes; reading another raises `AttributeError`, and `save()` writes what you changed.

### Fragments

`sql(text, **params)` (the function, not the method) is a piece of SQL to use inside a query. It goes wherever a condition, a column or an ordering goes, in model queries and table queries alike, so a query that needs one thing the builder lacks does not have to be rewritten by hand:

```python
from hayabusa.db import sql

Book.where(sql("lower(:c) = :t", c=Book.title, t="go"), Book.price < 20).all()
Book.where().order(sql("random()")).limit(3).all()
db.table("books").select("title", rank=sql("row_number() OVER (ORDER BY price)")).all()
```

A fragment's parameters follow the rules above. A model column as a parameter (`c=Book.title`) becomes the column's qualified name in that query.

### Different SQL per database

```python
db.sql({"postgresql": "SELECT now()", "sqlite": "SELECT datetime('now')", "*": "SELECT CURRENT_TIMESTAMP"}).scalar()
```

The keys are `db.dialect.name` values (`"sqlite"`, `"postgresql"`, `"mysql"`); `"*"` is the fallback. No entry for the database raises `ValueError`.

### The driver's connection

```python
with db.connection() as raw:           # psycopg.Connection, sqlite3.Connection, ...
    with raw.cursor() as cur:
        cur.execute("LISTEN jobs")
```

`db.connection()` hands over this thread's own driver connection for what nothing here covers: `COPY`, `LISTEN`, bulk loaders. It is the connection the rest of the thread's queries use, so inside `db.transaction()` it is part of that transaction. Outside one, committing is yours on MySQL; PostgreSQL and SQLite connections are in autocommit mode. A transaction begun on the connection (or, on MySQL, a write not committed) that is still open when the block ends is rolled back, with a `DbError`, so it cannot reach the next request that gets the connection. On MySQL that check needs `pymysql`; with `mysqlclient`, commit before the block ends.

## Transactions

```python
with db.transaction():
    order = Order.create(user=user, total=total)
    Product.where(Product.stock >= 1, id=pid).update(stock=Product.stock - 1)
    db.table("audit").insert(event="order", ref=order.id)
```

- The block commits when it ends and rolls back when any exception leaves it. The exception is raised again.
- Blocks nest. An inner block uses a savepoint, so an exception that leaves only the inner block undoes only its work.
- Model queries, table queries and native SQL in the block all take part.
- A transaction belongs to the current thread. Other threads are not inside it.
- Outside a block, each statement commits on its own.
- `@db.transaction()` also works as a decorator: each call runs in its own transaction.
- MySQL commits schema changes (`CREATE`, `ALTER`, `DROP`) at once, even inside a block.
- There is no isolation-level argument. Run `db.sql("SET TRANSACTION ISOLATION LEVEL ...").run()` first in the block where the database supports it.
- Begin transactions with `db.transaction()` only. A `BEGIN` run by hand (`execute_raw("BEGIN")`, or on `db.connection()`) that is still open when its connection goes back to the pool is rolled back, and the statement raises `DbError`: otherwise its uncommitted rows and locks would reach the next request on that connection.

### Per-request settings and row-level security

A block keeps its connection from start to end, and settings made with `SET LOCAL` (or `set_config(..., true)`) end with it. That makes per-user settings safe: two requests never see each other's value, however many threads share the connections. This is how to drive PostgreSQL row-level security from the signed-in user:

```python
@app.get("/notes")
@threaded
def notes(c):
    with db.transaction():
        db.sql("SELECT set_config('app.user_id', :u, true)", u=str(c.get("session")["user_id"])).scalar()
        return c.json(Note.all())       # the policy on notes reads current_setting('app.user_id', true)
```

```sql
ALTER TABLE notes ENABLE ROW LEVEL SECURITY;
CREATE POLICY own ON notes USING (owner_id::text = current_setting('app.user_id', true));
```

- Connect as a role that is not the table's owner and not a superuser: both skip row-level security (unless the table has `FORCE ROW LEVEL SECURITY`).
- Never set per-user state for the whole session (`SET` without `LOCAL`, `set_config(..., false)`, a temporary table) outside a block. It stays on the connection, and the next request that gets the connection sees it: in a test of 100 threads on 4 connections, 98 read another thread's value.
- The same holds for `SET search_path` in schema-per-tenant designs: use `SET LOCAL search_path` inside the block.
- Tested with 300 threads on 4 connections, each reading and writing its own rows: no thread saw a row or a setting of another.

## Connections, threads and processes

- **Threads.** A thread uses one connection at a time, and no other thread uses it meanwhile. `@threaded` handlers need no locking around queries.
- **Worker processes.** Each worker opens its own connections. A connection opened in the master before the workers start (by `migrate()` under `if __name__ == "__main__":`, for instance) is dropped in every worker and never shared.
- **How many.** At most `max_connections` per process. By default each server opens at most 64 in all, split across its workers (4 workers: 16 each; at least 1 each), so one server stays under PostgreSQL's default limit of 100 however many CPUs it has; several servers add up. A `max_connections` you set applies per worker as given. A thread holds a connection only while a statement or a transaction runs; between them it keeps it unless another thread needs one, so while a request waits on another service, other threads may use its connection. When all are busy, a query waits up to `pool_timeout` seconds and then raises `Unavailable`. `?max_connections=0` gives each thread that queries its own connection, with no limit; SQLite works that way by default.
- **Broken connections** are closed and replaced on the next query. The statement that hit the break raises `Unavailable`. Hayabusa never retries a statement. If the connection drops during commit, the database may have committed the write before the client received confirmation. Check the outcome or use an idempotency key before retrying. A connection that sat idle for 30 seconds is checked with `SELECT 1` before its next use and replaced if it no longer answers, so a database restart does not fail the next request on every idle connection.
- **Fail fast.** A failed connect raises `Unavailable`, and for the next two seconds further connects fail at once with `Unavailable("database unavailable (recent connect failure)")`, so requests do not each wait for the timeout while the database is down.
- **`db.close()`** closes the calling thread's connection. Its next query opens a new one.
- **`db.close_idle()`** closes idle pooled connections across threads in this process. Active transactions and checked-out connections stay open. For deterministic cleanup, stop submitting work, join the threads, then call `db.close_idle()`. The pool remains reusable. With `max_connections=0`, use `db.close()` in each thread.
- **SQLite and several workers.** SQLite allows one writer at a time. WAL mode (the default) lets reads go on during a write; other writers wait up to `timeout` seconds and then fail with `database is locked`. Keep transactions short, or use PostgreSQL or MySQL for write-heavy apps.

Database calls block. In a Hayabusa app, mark every handler that queries with `@threaded`; see [Concurrency](concurrency.md).

## Errors

Every error `hayabusa.db` raises for a database reason is a `DbError`, so `except DbError` catches them all:

| Exception | Raised when |
|---|---|
| `DbError` | The root. By itself: a statement failed in the driver (a syntax error, a missing table, a lock timeout). The message is the driver's one-line message. |
| `NotFound` | `get()` or `one()` matched no row. Each model has its own subclass: `except Book.NotFound`. |
| `MultipleFound` | `get()` or `one()` matched more than one row. `Book.MultipleFound` also works. |
| `Conflict` | The database refused a write for a unique, foreign-key, not-null or check constraint. |
| `Unavailable` | The database cannot be reached: the connect failed, the connection was lost, or no connection came free within `pool_timeout`. |
| `NotLoaded` | `book.author` was read and the query did not load it. See [Loading related rows](models.md#loading-related-rows). |
| `ValidationError` | A model refused a value before anything was sent. Also a `ValueError`. |
| `PreconditionFailed` | A [migration](migrations.md)'s precondition is false. |

A mistake in the code that builds a query is not a `DbError`:

| Exception | Raised when |
|---|---|
| `ValueError` | A name that is not a name, a parameter that does not match the SQL, an update with nothing to set, an update or delete without a condition. |
| `TypeError` | Something that is not a condition passed to `where()`, a function in `select()` without a name, a query used as a truth value. |
| `AttributeError` | A column the model does not have: `Book.titel`. |
| `RuntimeError` | A model that is not bound to a database. |
| `ImportError` | The driver for the URL's database is not installed. |
