# Database

`orm.Database` is one database: its URL, its connections and a query builder. Models read and write through the database they are bound to (see [Models](models.md)). The query builder, raw SQL and transactions are on the database itself.

```python
from hayabusa import orm

db = orm.Database("postgresql://app:secret@db.internal/app?sslmode=verify-full")

rows = (db.select("a.name", books=orm.Count("*"))
        .from_("books b")
        .join("authors a", "a.id", "b.author_id")
        .group_by("a.name")
        .order_by("-books")
        .all())                                      # [{"name": "Ann", "books": 3}, ...]

with db.transaction():
    db.update("stock").set(qty=orm.F("qty") - 1).where(sku="A1", qty__gt=0).execute()
    db.insert("orders").values(sku="A1", qty=1).execute()
```

Contents: [Connecting](#connecting) · [Binding models](#binding-models) · [Query builder](#query-builder) · [Raw SQL](#raw-sql) · [Transactions](#transactions) · [Connections, threads and processes](#connections-threads-and-processes) · [Errors](#errors)

## Connecting

```python
db = orm.Database(url, **options)
```

Creating a `Database` does not connect. Each thread opens its own connection on its first query. Create `Database` objects once, at import time.

| Database | URL | Extra package |
|---|---|---|
| SQLite | `sqlite:///app.db` (relative to the current directory), `sqlite:////var/data/app.db` (absolute) | none |
| PostgreSQL | `postgresql://user:password@host:5432/dbname?sslmode=verify-full` (or `postgres://`) | `psycopg[binary]` 3.2 or newer |
| MySQL, MariaDB | `mysql://user:password@host:3306/dbname` (or `mariadb://`) | `pymysql` (or `mysqlclient`) |
| SQL Server | `mssql://user:password@host:1433/dbname` (or `sqlserver://`) | `pyodbc` and an ODBC driver |
| Oracle | `oracle://user:password@host:1521/service_name` | `oracledb` |

- A `+driver` suffix is ignored: `postgresql+psycopg://...` is `postgresql://...`.
- User names and passwords are percent-decoded: write `p%40ss` for `p@ss`.
- Missing parts default to host `127.0.0.1` and the database's usual port. PostgreSQL also defaults to user and database `postgres`.
- An unknown scheme raises `KeyError`.
- SQLite needs version 3.35 or newer. `sqlite://` and `sqlite:///:memory:` give every thread its own empty database, so use a file.

### Options

Give options as URL query parameters (`?max_connections=10`) or as keyword arguments, which win over the URL. Unknown options are ignored.

| Option | Database | Default | Meaning |
|---|---|---|---|
| `max_connections` | all | `0` | Most connections one process opens. `0`: one per thread that queries. See [Connections](#connections-threads-and-processes). |
| `pool_timeout` | all | `5` | Seconds to wait for a free connection when all `max_connections` are busy, then `DatabaseError`. |
| `timeout` | SQLite | `5` | Seconds a statement waits for another connection's lock. |
| `journal_mode` | SQLite | `"wal"` | `"wal"` sets WAL mode, any other value `DELETE`; `journal_mode=""` leaves it alone. |
| `connect_timeout` | PostgreSQL, MySQL, SQL Server | `5` | Seconds to wait for a connection (at least 2 on PostgreSQL). |
| `query_timeout` | PostgreSQL | `10` | The server cancels a statement that runs longer. `0` disables it. Also sets the TCP keepalive time. |
| `sslmode` | PostgreSQL | `"disable"` | `disable`, `require`, `verify-ca`, `verify-full`. Use `verify-full` across any network you do not control. |
| `sslrootcert` | PostgreSQL | system CAs with `verify-full` | A CA file to check the server's certificate against. |
| `driver` | SQL Server | `"ODBC Driver 18 for SQL Server"` | The ODBC driver name. |
| `encrypt`, `trust_server_certificate` | SQL Server | `"yes"`, `"no"` | ODBC settings of the same names. |

There are no options for isolation level, statement caching or retries.

### Attributes

| Attribute | Value |
|---|---|
| `db.url` | The URL as given. |
| `db.scheme` | The URL scheme without `+driver`. |
| `db.options` | URL query parameters merged with keyword options. |
| `db.dialect.name` | `"sqlite"`, `"postgresql"`, `"mysql"`, `"mssql"` or `"oracle"`. |
| `db.models` | The models passed to `bind()`, in order. |

## Binding models

```python
db.bind([Author, Tag, Book])
```

`bind()` makes each model, and the link tables of its many-to-many fields, read and write through `db`. A model uses one database at a time: binding it again moves it. Bind once at startup, after the models are defined. A query on a model that is not bound raises `RuntimeError("Book is not bound to a database: call db.bind([Book])")`.

To use several databases, bind each group of models to its own `Database`. For one query on another database, pass it: `Book.using(replica).filter(...)`, `book.save(db=archive)`.

## Query builder

The query builder writes SQL over table and column names, without models. Use it for reports, joins the models do not describe, and tables that have no model. Rows come back as plain dicts.

Every builder method returns a new builder and leaves the old one unchanged, so a half-built query can be reused:

```python
recent = db.select("id", "title").from_("books").where(published__gte=cutoff)
cheap = recent.where(price__lt=10).order_by("price")       # recent is unchanged
```

### Names

Builders take names, never SQL text:

| Form | Example | SQL (PostgreSQL) |
|---|---|---|
| column | `"title"` | `"title"` |
| table.column | `"b.title"` | `"b"."title"` |
| all columns | `"*"`, `"b.*"` | `*`, `"b".*` |
| with an alias | `"b.title AS t"`, `"b.title t"` | `"b"."title" "t"` |
| table with an alias | `"books b"`, `"books AS b"` | `"books" "b"` |
| schema.table | `"public.books"` | `"public"."books"` |

Names are checked and quoted. Anything else, such as a function call, an expression or a subquery, raises `ValueError`; write that query with [raw SQL](#raw-sql). Values are always sent as bound parameters. Together this means a builder query cannot be changed by user input.

Quoted names keep their case. On PostgreSQL and Oracle a table created without quotes (`CREATE TABLE Books`) is stored as `books` or `BOOKS` respectively; name it as it is stored.

### Select

```python
q = db.select(*columns, **aggregates).from_(table)
```

| Method | Effect |
|---|---|
| `db.select(*columns, **aggregates)` | The columns to return. No columns and no aggregates means `*`. |
| `.from_(table)` | The table, with an optional alias. Required. |
| `.join(table, left, right)` | `JOIN table ON left = right` |
| `.left_join(table, left, right)` | `LEFT JOIN table ON left = right` |
| `.where(*conditions, **lookups)` | Filter rows; repeated calls AND together. See [Conditions](#conditions). |
| `.group_by(*columns)` | `GROUP BY` |
| `.having(*conditions, **lookups)` | Filter groups, on aggregate names: `having(n__gt=1)` |
| `.order_by(*keys)` | Columns, aliases or aggregate names; `-` first for descending. Replaces earlier ordering. |
| `.limit(n)`, `.offset(n)` | Each call replaces the earlier value. |
| `.distinct()` | `SELECT DISTINCT` |

Run it with one of these:

| Method | Returns |
|---|---|
| `.all()` | Every row, as a list of dicts. `[]` when there are none. |
| `for row in q` | The same rows. |
| `.first()` | The first row as a dict, or `None`. |
| `.value()` | The first column of the first row, or `None`. |
| `.count()` | How many rows the select returns: `SELECT COUNT(*) FROM (select) sub`. |
| `.sql()` | `(sql, params)`: the statement it would run, for debugging. |

Dict keys are the column names the database reports: the column name, or its alias. Two result columns with the same name raise `ValueError`, which happens with `select()` over a join; select `"b.*"` or alias the clashing column.

```python
db.select("b.title", "a.name AS author").from_("books b") \
    .left_join("authors a", "a.id", "b.author_id") \
    .where({"a.name__icontains": "ann"}) \
    .order_by("b.title") \
    .limit(20) \
    .all()
# [{"title": "Go", "author": "Ann"}, ...]

db.select().from_("books").where(id=7).first()            # {"id": 7, "title": ..., ...} or None
db.select("title").from_("books").order_by("-id").value() # the newest title
db.select().from_("books").where(price__lt=10).count()    # 12
```

### Aggregates

Aggregates are keyword arguments of `select()`. The keyword is the column's name in the result, and `having()` and `order_by()` use it:

```python
from hayabusa.orm import Count, Sum, Avg, Min, Max

db.select("a.name", books=Count("*"), total=Sum("b.price"), authors=Count("b.author_id", distinct=True)) \
    .from_("books b").join("authors a", "a.id", "b.author_id") \
    .group_by("a.name") \
    .having(books__gte=2, total__gt=50) \
    .order_by("-total") \
    .all()
```

`Count`, `Sum`, `Avg`, `Min` and `Max` each take a column name (or `"*"`) and `distinct=False`. A keyword value that is not one of them raises `TypeError`. Results are what the driver returns: `Sum` over a decimal column may be a `Decimal` on one database and a float on another.

### Conditions

`where()` and `having()` take the lookups that model queries use, on column names:

| Lookup | SQL |
|---|---|
| `col=v`, `col__exact=v` | `= v`; `None` becomes `IS NULL` |
| `col__ne=v` | `<> v`; `None` becomes `IS NOT NULL` |
| `col__gt`, `__gte`, `__lt`, `__lte` | `>`, `>=`, `<`, `<=` |
| `col__in=[...]` | `IN (...)`; an empty list matches nothing |
| `col__range=(lo, hi)` | `BETWEEN lo AND hi` |
| `col__isnull=True` | `IS NULL` (`False`: `IS NOT NULL`) |
| `col__contains`, `__startswith`, `__endswith` | `LIKE`, with `%` and `_` in the value matched literally |
| `col__iexact`, `__icontains`, `__istartswith`, `__iendswith` | the same, ignoring case |

A keyword cannot contain a dot, so pass qualified names in a dict: `where({"b.price__lt": 10, "a.name": "Ann"})`. Combine conditions with `Q`, and compare with another column with `F`:

```python
from hayabusa.orm import Q, F

db.select().from_("books").where(Q(price__lt=10) | Q(title__startswith="Go"), ~Q(author_id=3)).all()
db.select().from_("products").where(stock__lt=F("reorder_level")).all()
db.select().from_("books b").where(Q(**{"b.price__gt": 10})).all()
```

A model instance as a value stands for its primary key: `where(author_id=ann)`.

### Insert

```python
db.insert("tags").values({"name": "python"}, {"name": "web"}).execute()   # 2
db.insert("tags").values(name="rust").execute()                           # 1
```

`values()` takes one dict per row, and keywords for one more row. It can be called again to add rows. `.execute()` inserts every row, in one transaction when there is more than one, and returns the number of rows written. An insert without rows raises `ValueError`.

`.sql()` returns the statement of a one-row insert; `.statements()` returns `[(sql, params), ...]`, one per row.

The builder does not return the new rows' keys. Use [`Model.create`](models.md#create-read-update-delete) when you need them.

### Upsert

`on_conflict()` turns an insert into an upsert: when the row would duplicate the given unique columns, the existing row is updated instead.

```python
db.insert("stock").values(sku="A1", qty=5).on_conflict("sku").execute()                   # set qty on a match
db.insert("stock").values(sku="A1", qty=5, note="x").on_conflict("sku", update=["qty"]).execute()
db.insert("tags").values(name="python").on_conflict("name", update=()).execute()          # keep the row
```

| `update=` | On a match |
|---|---|
| `None` (default) | every column given, except the conflict columns |
| a list of names | only those columns |
| `()` | nothing: the existing row is kept, and no error is raised |

The conflict columns need a unique constraint or unique index. The SQL depends on the database:

| Database | Statement | Notes |
|---|---|---|
| PostgreSQL, SQLite | `INSERT ... ON CONFLICT (cols) DO UPDATE SET ...` / `DO NOTHING` | Raises `DatabaseError` if the columns are not unique. |
| MySQL, MariaDB | `INSERT ... ON DUPLICATE KEY UPDATE ...` | Matches on **any** unique key of the table, not only the given columns. An updated row counts as 2 in the row count. |
| SQL Server | `MERGE ... WITH (HOLDLOCK)` | |
| Oracle | `MERGE ... USING (SELECT ... FROM dual)` | |

For models, [`Model.upsert`](models.md#upsert) does the same with validation, and returns the row.

### Update and delete

```python
db.update("books").set(price=F("price") * 2, active=False).where(author_id=7).execute()   # rows changed
db.update("books").set({"note": None}).where(id__in=[1, 2, 3]).execute()
db.delete("sessions").where(expires__lt=now).execute()                                   # rows deleted
```

| Method | Effect |
|---|---|
| `db.update(table)` | Start an `UPDATE`. |
| `.set(*dicts, **values)` | The columns to set. Values may be `F` expressions: `F("price") * 2`, `F("a") + F("b")`. Repeated calls merge. An update with nothing to set raises `ValueError`. |
| `db.delete(table)` | Start a `DELETE`. |
| `.where(...)` | As for select. **Without `where`, every row is updated or deleted**, as in SQL. |
| `.execute()` | Run it; returns the number of rows the driver reports. |
| `.sql()` | `(sql, params)` |

A builder does nothing until `.execute()` runs it. `execute()` on a select raises `TypeError`.

### Values and results

Builder values go to the driver as they are, like [raw SQL](#raw-sql) values and unlike model values:

- A model instance stands for its primary key.
- JSON must already be text: `json.dumps(v)`.
- On SQLite, pass decimals as `str(d)` and datetimes as ISO text if you want them stored the way models store them.
- Results are the driver's values: SQLite returns dates and datetimes as text and decimals as numbers. Read through a model when you want field types back.

## Raw SQL

For SQL that neither the models nor the builder express, write it yourself with `:name` parameters:

```python
db.query("SELECT id, title FROM books WHERE author_id = :author AND price < :max", author=ann, max=20)
# [{"id": 1, "title": "Go"}, {"id": 3, "title": "Zig"}]       every row, as a dict; [] when none

db.query_one("SELECT id, title FROM books WHERE id = :id", id=1)
# {"id": 1, "title": "Go"}                                     the row, or None

db.query_value("SELECT COUNT(*) FROM books WHERE price < :max", max=20)
# 2                                                            the single value, or None

db.execute("DELETE FROM books WHERE id IN (:ids)", ids=[3, 4, 5])
# 3                                                            the number of rows changed

db.execute_raw("VACUUM")                                       # no parameters, nothing returned
```

| Method | Returns |
|---|---|
| `db.query(sql, **params)` | Every row, as a list of dicts. |
| `db.query_one(sql, **params)` | The only row as a dict, or `None`. More than one row raises `orm.MultipleObjectsReturned`. |
| `db.query_value(sql, **params)` | The first column of the only row, or `None`. More than one row raises `MultipleObjectsReturned`; a result without exactly one column raises `ValueError`. |
| `db.execute(sql, **params)` | The driver's row count: rows changed, or `-1` for DDL on SQLite. |
| `db.execute_raw(sql)` | Nothing. Runs the SQL as written, with no parameters, no error translation and no commit of its own. |

- Every value is sent as a bound parameter, never pasted into the SQL. Table and column names cannot be parameters.
- A model instance stands for its primary key (`author=ann`).
- A list or tuple expands to one parameter per item, for `IN (:ids)`. An empty list raises `ValueError`.
- A name in the SQL without a value, or a value whose name is not in the SQL, raises `ValueError`.
- `:name` inside a quoted string is left alone, and so are PostgreSQL casts (`price::text`) and Oracle's `:1`.
- Dict keys are the names the database reports. Alias computed and clashing columns (`COUNT(*) AS n`). Two columns with the same name raise `ValueError`. Oracle reports unquoted names in capitals.
- Values and results are not converted, as with the [query builder](#values-and-results).

To get model instances back from your own SQL, use [`Model.raw()`](models.md#running-a-query), which takes the driver's own placeholders (`?` on SQLite, `$1` on PostgreSQL).

## Transactions

```python
with db.transaction():
    order = Order.create(user=user, total=total)
    Product.filter(id=pid, stock__gte=1).update(stock=F("stock") - 1)
    db.insert("audit").values(event="order", ref=order.id).execute()
```

- The block commits when it ends and rolls back when any exception leaves it. The exception is raised again.
- Blocks nest. An inner block uses a savepoint, so an exception that leaves only the inner block undoes only its work.
- Model queries, builder statements and raw SQL in the block all take part.
- A transaction belongs to the current thread. Other threads are not inside it.
- Outside a block, each statement commits on its own.
- `@db.transaction()` also works as a decorator: each call runs in its own transaction.
- MySQL and Oracle commit schema changes (`CREATE`, `ALTER`, `DROP`) at once, even inside a block.
- There is no isolation-level argument. Run `db.execute_raw("SET TRANSACTION ISOLATION LEVEL ...")` first in the block where the database supports it.

## Connections, threads and processes

- **Threads.** Each thread has its own connection, opened on first use. `@threaded` handlers need no locking around queries.
- **Worker processes.** Each worker opens its own connections. A connection opened in the master before the workers start (by `orm.migrate()` under `if __name__ == "__main__":`, for instance) is dropped in every worker and never shared.
- **How many.** By default one connection per thread that queries: up to `threads + 1` per worker (65 with the default `threads=64`), so servers × workers × 65 in all. `?max_connections=N` caps one process at N: a thread then holds a connection only while a statement or a transaction runs, and threads take turns. When all N are busy, a query waits up to `pool_timeout` seconds and then raises `DatabaseError`.
- **Broken connections** are closed and replaced on the next query. The statement that hit the break raises `DatabaseError`. Statements are never retried, because repeating a write is not always safe.
- **Fail fast.** After a failed connect, further connects fail at once for two seconds (`orm.FAIL_FAST_SECONDS`) with `DatabaseError("database unavailable (recent connect failure)")`, so requests do not each wait for the timeout while the database is down. The failed attempt itself raises the driver's own exception.
- **`db.close()`** closes the calling thread's connection. Its next query opens a new one.
- **SQLite and several workers.** SQLite allows one writer at a time. WAL mode (the default) lets reads go on during a write; other writers wait up to `timeout` seconds and then fail with `database is locked`. Keep transactions short, or use PostgreSQL or MySQL for write-heavy apps.

Database calls block. In a Hayabusa app, mark every handler that queries with `@threaded`; see [Concurrency](concurrency.md).

## Errors

All of these are in `hayabusa.orm`:

| Exception | Raised when |
|---|---|
| `DatabaseError` | A statement fails in the driver: a syntax error, a missing table, a lock timeout, a lost connection. The message is the driver's one-line message. Also: no free connection within `pool_timeout`, and connects during the fail-fast window. |
| `IntegrityError` | A subclass of `DatabaseError`: a unique, foreign-key, not-null or check constraint was violated. |
| `MultipleObjectsReturned` | `query_one` or `query_value` got more than one row. |
| `ValueError` | A name the builder does not accept, a builder with nothing to run, or a raw-SQL parameter that does not match. |
| `TypeError` | A builder aggregate that is not `Count`/`Sum`/`Avg`/`Min`/`Max`, or `execute()` on a select. |

The first failed connect raises the driver's own exception (for example `psycopg.OperationalError`), not an `orm` one.
