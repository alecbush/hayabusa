# hayabusa API reference: hayabusa.db (database and models)

Part of the hayabusa agent skill (see SKILL.md). Generated from the source and checked by running every example.

## Database and models (hayabusa.db)

```python
from hayabusa.db import Database, Model, col, ref, many, fn, sql, ident    # every name below is in hayabusa.db
```

`hayabusa.db` supports SQLite (stdlib `sqlite3`), PostgreSQL (`psycopg` 3), MySQL/MariaDB (`pymysql`, or `mysqlclient` as a fallback), SQL Server (`pyodbc`) and Oracle (`oracledb`). Only the driver for the URL scheme you use is imported, and only when the first connection opens. Every value goes to the database as a bound parameter. Identifiers come from model definitions, or are checked and quoted.

The whole surface, in one place:

- **Models**: fields are annotations (`title: str = col(max_length=200)`). `Book.price` on the class is a column object.
- **One `Query`**: `Book.where(...)` (rows are instances) and `db.table("books")` (rows are dicts) return the same type. It is immutable; it runs only on `.all()`, `.first()`, `.one()`, `.get()`, `.scalar()`, `.count()`, `.exists()`, iteration, or a write (`.update()`, `.delete()`, `.insert()`, `.upsert()`, `.create()`).
- **Native SQL**: `db.sql("... :name", name=value)`.
- **Removed, do not write**: `filter`, `exclude`, `order_by`, `price__lt` lookups, `Q`, `F`, `Count(...)`-style classes, `values`, `values_list`, `annotate`, `aggregate`, `select_related`, `prefetch_related`, `get_or_create`, `bulk_create`, slicing a query, `db.query`, `db.query_one`, `db.query_value`, `db.execute`, `Model.raw`, `db.select(...)`, `db.bind([list])`, `save(update_fields=...)`, `DoesNotExist`, `IntegrityError`, `DatabaseError`.

The examples below run in order in one Python session. Each one uses the names that earlier examples define. They were tested on SQLite and Python 3.13. Most use `db`, `Author`, `Tag` and `Book` from [Quick start](#quick-start).

### Quick start

```python
import datetime, decimal
from hayabusa.db import Database, Model, col, fn, ident, many, migrate, ref, sql

db = Database("sqlite:///app.db")           # file app.db in the current directory

class Author(Model):
    name: str = col(max_length=100)
    email: str = col(max_length=200, unique=True)
    joined: datetime.datetime = col(auto_now_add=True)

class Tag(Model):
    name: str = col(max_length=30, unique=True)

class Book(Model):
    title: str = col(max_length=200, index=True)
    price: decimal.Decimal = col(digits=10, places=2, default=0)
    published: datetime.date | None                      # "| None": the column allows NULL
    meta: dict = {}                                      # JSON; each row gets its own copy
    author: Author = ref(backref="books", on_delete="cascade")
    tags: list[Tag] = many(backref="books")

db.bind(Author, Tag, Book)                  # required before any query; varargs, not a list
migrate(db.models)                          # CREATE TABLE for missing tables; safe to run on every start

ann = Author.create(name="Ann", email="ann@example.com")
go = Book.create(title="Go", price="12.50", author=ann)
Book.create(title="Zig", price=30, author=ann)

cheap = Book.where(Book.price < 20).order(Book.title).all()
assert [b.title for b in cheap] == ["Go"]
assert Book.where(Book.author.name == "Ann").count() == 2
assert go.price == decimal.Decimal("12.50") and go.author_id == ann.id
```

### Database

```
Database(url, **options)
```

The `Database` object holds a URL, a dialect and one connection per thread. Creating it does not connect: each thread opens its connection on its first query.

#### URL formats

| Database | URL | Driver |
|---|---|---|
| SQLite, relative file | `sqlite:///app.db` (relative to the process's current directory) | stdlib |
| SQLite, absolute file | `sqlite:////var/data/app.db` | stdlib |
| SQLite, in memory | `sqlite://` or `sqlite:///:memory:` (a separate, empty database for each thread) | stdlib |
| PostgreSQL | `postgresql://user:pass@host:5432/dbname?sslmode=verify-full`, or the scheme `postgres://` | `psycopg` 3 |
| MySQL / MariaDB | `mysql://user:pass@host:3306/dbname`, or the scheme `mariadb://` | `pymysql`, else `MySQLdb` |
| SQL Server | `mssql://user:pass@host:1433/dbname`, or the scheme `sqlserver://` | `pyodbc` |
| Oracle | `oracle://user:pass@host:1521/service_name` | `oracledb` |

- A `+driver` suffix on the scheme is ignored: `postgresql+psycopg://...` means `postgresql`.
- An unknown scheme raises `ValueError` in `Database()`, naming the supported ones.
- User name and password are percent-decoded, so `p%40ss` means `p@ss`.
- Defaults when a part is missing:
  - PostgreSQL: host `127.0.0.1`, port 5432, user `postgres`, database `postgres`.
  - MySQL: host `127.0.0.1`, port 3306, charset `utf8mb4`.
  - SQL Server: port 1433.
  - Oracle: port 1521. The DSN is `host:port/service_name`.
- Each new connection is set up as follows:
  - PostgreSQL: autocommit on, session time zone UTC, `statement_timeout` from `query_timeout`, and TCP keepalives on.
  - SQLite: `PRAGMA foreign_keys = ON`, and `PRAGMA journal_mode` as the table below describes. The `sqlite3` connection uses `isolation_level=None`.
  - MySQL, SQL Server and Oracle: autocommit off. `hayabusa.db` commits after each statement that runs outside `transaction()`.

#### Options

You can give options as URL query parameters (`?max_connections=10`) or as keyword arguments. A keyword argument overrides a query parameter of the same name. Query-parameter values arrive as strings and are converted where needed. Unknown options are ignored.

| Option | Applies to | Default | Meaning |
|---|---|---|---|
| `max_connections` | all | `32` (SQLite: `0`) | Maximum connections per process. `0` means one connection per thread that queries, with no limit. With N > 0, a thread holds a connection only while a statement, a `transaction()` block or a migration runs. Between those, another thread can take the connection over. On SQLite, N > 0 also sets `check_same_thread=False`. |
| `pool_timeout` | all | `5` | Seconds to wait for a free connection when all `max_connections` are in use. When the wait runs out, `Unavailable("no free database connection after 5 s (max_connections=N)")` is raised. |
| `timeout` | SQLite | `5` | The `sqlite3` busy timeout, in seconds: how long a statement waits for a lock that another connection holds. |
| `journal_mode` | SQLite | `"wal"` | `"wal"` sets `PRAGMA journal_mode = WAL`. Any other non-empty value sets `DELETE`. A falsy value, given as a keyword argument (`journal_mode=""`), leaves the journal mode unchanged. In-memory databases are never changed. |
| `connect_timeout` | PostgreSQL, MySQL, SQL Server | `5` | Connect timeout in seconds. On PostgreSQL it is rounded and raised to at least 2. On SQL Server it is passed to `pyodbc` as `timeout`. Oracle ignores it. |
| `query_timeout` | PostgreSQL, MySQL, SQL Server, Oracle | `10` | A statement that runs longer than this many seconds fails. `0` disables the limit. Migrations (`migrate()`, `upgrade()`, `downgrade()`) run without it. PostgreSQL: `statement_timeout`, and the same value sets the TCP keepalive idle time. MySQL: pymysql's `read_timeout` and `write_timeout` (whole seconds, at least 1); mysqlclient gets no limit. SQL Server: the pyodbc connection `timeout` (whole seconds, at least 1). Oracle: `call_timeout`. |
| `sslmode` | PostgreSQL | `"prefer"` | Passed to libpq: `disable`, `prefer`, `require`, `verify-ca`, `verify-full`, and so on. `prefer` encrypts when the server offers TLS, without checking its certificate. |
| `ssl`, `sslca` | MySQL | off | `ssl=1`: TLS checked against the system CAs (certificate and host name). `sslca=<file>`: checked against that CA. `ssl=insecure`: TLS, no checks. pymysql only. |
| `ssl` | Oracle | off | `ssl=1`: connect over TCPS. |
| `sslrootcert` | PostgreSQL | `"system"` with `verify-full`, otherwise unset | A CA file to check the server certificate against. |
| `driver` | SQL Server | `"ODBC Driver 18 for SQL Server"` | The ODBC driver name. |
| `encrypt` | SQL Server | `"yes"` | The ODBC `Encrypt` setting. |
| `trust_server_certificate` | SQL Server | `"no"` | The ODBC `TrustServerCertificate` setting. |

There are no options for isolation level, statement caching or retries.

```python
db_mem = Database("sqlite://", timeout=1, journal_mode="")
assert db_mem.scheme == "sqlite" and db_mem.dialect.name == "sqlite"
assert db_mem.options == {"timeout": 1, "journal_mode": ""}
pg = Database("postgresql+psycopg://app:s3cret@db.internal/app?sslmode=verify-full&max_connections=10")
assert pg.scheme == "postgresql" and pg.options["max_connections"] == "10"   # nothing connects yet
```

#### Attributes

| Attribute | Value |
|---|---|
| `url` | The URL string as given. |
| `scheme` | The normalized scheme: `"sqlite"`, `"postgresql"`, `"postgres"`, `"mysql"`, `"mariadb"`, `"mssql"`, `"sqlserver"` or `"oracle"`. |
| `options` | A dict of the query parameters merged with the keyword arguments. |
| `dialect.name` | `"sqlite"`, `"postgresql"`, `"mysql"`, `"mssql"` or `"oracle"`. |
| `models` | A list of the models passed to `bind()`, in order, without duplicates. |

#### `db.bind(*models) -> None`

`bind()` makes each model use this database. It also binds the link tables of the models' many-to-many relations. A model uses one database at a time: binding it to another database moves it, but the model stays listed in the old database's `.models`. Call `bind()` at startup, after the models are defined. A list instead of separate arguments raises `TypeError`. A query on an unbound model raises `RuntimeError("X is not bound to a database: call db.bind(X)")`. To send one query to another database, use `Book.using(db)` or `save(db=...)` / `delete(db=...)`.

#### Native SQL: `db.sql(text, **params)`

`db.sql()` returns a statement object. Nothing runs until one of its methods is called, and it can run more than once.

| Method | Returns |
|---|---|
| `.all()`, iteration | `list[dict]`, one dict per row, keyed by the column names the database reports. |
| `.first()` | The first row as a dict, or `None`. |
| `.one()` | The only row. No row raises `NotFound`; more than one raises `MultipleFound`. |
| `.scalar()` | The single column of the first row, or `None` when there is no row. A result that does not have exactly one column raises `ValueError`. |
| `.run()` | The driver's row count: rows changed for `INSERT`/`UPDATE`/`DELETE`, `-1` for DDL on SQLite. |
| `.as_(Model)` | The same statement, whose rows become model instances. Result columns are matched to the model's columns by name and converted. A column the model lacks raises `ValueError`. A row with only some columns has only those attributes; reading another raises `AttributeError`. |
| `.sql()` | `(sql, params)` as sent to the driver. |

Parameters use `:name` on every database:

- A value is bound, never interpolated. A model instance stands for its primary key.
- A list or tuple expands to one placeholder per item (`IN (:ids)`). An empty one raises `ValueError`.
- `ident("name")` or `ident("table.column")` inserts a checked, quoted identifier. Use it when a table or column name comes from a variable. A string that is not a name raises `ValueError`.
- A `sql(...)` fragment or a model column (`Book.title`) as a parameter is inserted as SQL.
- A `:name` without a value, or a value without a `:name`, raises `ValueError`.
- `:name` inside quotes, PostgreSQL `::casts` and Oracle `:1` are left alone.
- `text` may be a dict keyed by `db.dialect.name` with `"*"` as the fallback; no matching key raises `ValueError`.
- Two result columns with the same name raise `ValueError`: alias them.
- Result values are the driver's (on SQLite, dates are text and decimals are numbers) unless `.as_(Model)` is used.
- Never build `text` with an f-string or `%` from request data.

```python
q = db.sql("SELECT id, title FROM books WHERE author_id = :a AND price < :max ORDER BY id", a=ann, max=100)
assert q.all() == [{"id": 1, "title": "Go"}, {"id": 2, "title": "Zig"}]
assert q.first() == {"id": 1, "title": "Go"}
assert db.sql("SELECT COUNT(*) FROM books WHERE id IN (:ids)", ids=[1, 2, 99]).scalar() == 2
assert db.sql("UPDATE books SET price = price + 0 WHERE id = :id", id=1).run() == 1
assert db.sql("SELECT title FROM :t ORDER BY :c DESC", t=ident("books"), c=ident("books.title")).first() == {"title": "Zig"}
cheap = db.sql("SELECT * FROM books WHERE price < :max", max=20).as_(Book).all()
assert cheap[0].price == decimal.Decimal("12.50")           # converted, as in a model query
assert db.sql({"sqlite": "SELECT 1", "*": "SELECT 2"}).scalar() == 1
try:
    db.sql("SELECT :a").all()
except ValueError as e:
    assert str(e) == "no value for :a"
```

`sql(text, **params)` (module function) is a fragment for use inside a `Query`: as a condition in `where()`/`having()`, as a named column in `select()`, or in `order()`. Same parameter rules.

```python
assert [b.title for b in Book.where(sql("lower(:c) = :t", c=Book.title, t="go"))] == ["Go"]
assert db.table("books").select("title", n=sql("length(title)")).order("title").first() == {"title": "Go", "n": 2}
```

`db.connection()` is a context manager that yields this thread's driver connection (`sqlite3.Connection`, `psycopg.Connection`, ...) for what nothing here covers (`COPY`, `LISTEN`). Inside `db.transaction()` it is that transaction's connection.

```python
with db.connection() as raw:
    assert raw.execute("SELECT 41 + 1").fetchone()[0] == 42
```

#### Transactions: `db.transaction()`

```python
with db.transaction() as tx:     # tx is db
    ...
```

- `transaction()` commits when the block exits normally. Any exception, including `BaseException`, rolls the transaction back and is re-raised.
- Blocks nest. An inner block uses a savepoint, so an exception that leaves the inner block undoes only the inner block's work.
- A transaction belongs to the current thread and its connection. Other threads are not inside it.
- Outside a transaction block, every statement commits on its own (autocommit).
- PostgreSQL and SQLite get an explicit `BEGIN`. On SQLite this is a deferred `BEGIN`. The other databases use the driver's implicit transaction.
- MySQL and Oracle commit DDL immediately, even inside a transaction block.
- `transaction()` returns a `contextlib` context manager, so `@db.transaction()` also works as a decorator: each call of the function then runs in its own transaction.
- There is no `atomic` and no isolation-level argument. For a different isolation level, run `db.sql("SET TRANSACTION ...").run()` first thing inside the block on databases that support it.

```python
try:
    with db.transaction():
        Author.create(name="Tmp", email="tmp@example.com")
        raise RuntimeError("abort")
except RuntimeError:
    pass
assert not Author.where(email="tmp@example.com").exists()

with db.transaction():
    Author.create(name="Outer", email="outer@example.com")
    try:
        with db.transaction():                       # SAVEPOINT
            Author.create(name="Inner", email="inner@example.com")
            raise ValueError
    except ValueError:
        pass
assert Author.where(email="outer@example.com").exists()
assert not Author.where(email="inner@example.com").exists()

@db.transaction()
def rename(author_id, name):
    Author.where(id=author_id).update(name=name)
rename(ann.id, "Ann")
```

#### Connections, threads and processes

- **Threads:** a thread uses one connection at a time, and no other thread uses it meanwhile. You need no lock around queries. Threads share at most `max_connections` connections per process (see [Options](#options)); a thread keeps its connection between queries unless another thread needs one.
- **Worker processes:** after `os.fork()`, the child drops the connection it inherited, without closing it, and opens a new one on its first query. This uses `os.register_at_fork`. A connection opened in the master process, for example by `migrate()` under `if __name__ == "__main__":` before `app.listen()`, therefore never serves a worker. Spawned workers (Windows, or `HAYABUSA_SPAWN=1`) import the modules again and get their own `Database` objects.
- **Total connections:** at most `max_connections` (32 by default) per process, so servers × workers × 32 across a deployment. SQLite defaults to one connection per thread.
- **Broken connections:** a connection that has dropped is closed and replaced on the next query. The failing statement raises `Unavailable`. A statement is never retried.
- **Fail fast:** after a connect attempt fails, every connect attempt for the next `FAIL_FAST_SECONDS` seconds (`2.0`) raises `Unavailable("database unavailable (recent connect failure)")` at once. The failed attempt itself raises `Unavailable("cannot connect to the database: ...")`; a missing driver stays an `ImportError`.
- **`db.close()`** closes the calling thread's connection only. The next query in that thread opens a new connection.

### Models

```python
class Review(Model):
    __table__ = "book_reviews"                  # optional
    __unique_together__ = [("book", "stars")]  # optional: UNIQUE over several columns (field names)
    stars: int = 5
    book: "Book" = ref(backref="reviews")                # a string: a model defined later, or this one
```

- **Table name:** the class name in snake case plus `s` (`es` after `s`, `x`, `z`, `ch`, `sh`): `Book` → `books`, `BookTag` → `book_tags`, `Category` → `categorys`. Override with `__table__`.
- **Primary key:** an implicit `id` (auto-increment integer) unless a field has `primary_key=True`. For a 64-bit key write `id = AutoField(big=True)`. No composite keys. A reference cannot be the key.
- **Annotations are the fields.** A string annotation names a model defined later or the model itself (`parent: "Node | None" = ref(backref="children")`).
- **Not supported:** model inheritance (a subclass does not inherit fields), abstract models, `class Meta`, `choices`, validators.
- **Reserved names:** a field or backref named like a model, query or column method (`where`, `get`, `all`, `save`, `delete`, `desc`, `contains`, ...) raises `TypeError` at class definition. Use another attribute name with `col(column="where")`.
- An annotation with no column type (`complex`, an arbitrary class) raises `TypeError` at class definition.

#### Field types

| Annotation | `col()` options | Python value | Accepts on save |
|---|---|---|---|
| `int` | `big=True` | `int` | `int`, not `bool` |
| `float` | | `float` | `int`, `float`, `Decimal`, not `bool` |
| `decimal.Decimal` | `digits=12`, `places=2` | `Decimal` with `places` decimals | `int`, `float`, `str`, `Decimal`; rounded half-even; too many digits is an error |
| `str` | `max_length=None` | `str` | `str` up to `max_length` characters |
| `bool` | | `bool` | `bool` only |
| `datetime.datetime` | `tz=True`, `auto_now=False`, `auto_now_add=False` | `datetime`, UTC when `tz=True` | aware `datetime` (`tz=True`) or naive (`tz=False`) |
| `datetime.date` | | `date` | `date`, not `datetime` |
| `datetime.time` | | `time` | `time` |
| `dict`, `list`, `dict[...]`, `list[...]`, `typing.Any` | | JSON value | anything `json.dumps` accepts |
| `bytes` | | `bytes` | `bytes`, `bytearray`, `memoryview` |
| `uuid.UUID` | | `UUID` | `UUID`, or text that parses as one |
| a model (`Author`) | via `ref(...)` | the related instance | a saved instance or its key |
| `list[Tag]` | via `many(...)` | a query | not a column |

- **Nullable** exactly when the annotation has `| None` or `Optional[...]`.
- **Default:** `name: T = value` or `col(default=value_or_function)`. A function is called per new instance. A list or dict default is deep-copied per instance. No default: the attribute is `None` until set, and saving `None` to a non-nullable column raises `ValidationError`.
- **`col()` options for every type:** `default`, `unique=False`, `index=False`, `primary_key=False`, `column=<attribute name>`.
- **`auto_now_add=True`** sets the value on first save, overwriting a given value. **`auto_now=True`** sets it on every `save()`, `update()` and `upsert()`.
- Field classes (`Text`, `Int`, `BigInt`, `Float`, `Decimal`, `Bool`, `DateTime`, `Date`, `Time`, `JSON`, `Bytes`, `UUID`, `AutoField`, `ForeignKey`, `ManyToMany`) still exist. Migration files use them (`db.Text(max_length=200, null=True)`); models use annotations.

Column types per database:

| Annotation | SQLite | PostgreSQL | MySQL | SQL Server | Oracle |
|---|---|---|---|---|---|
| `int` / with `big=True` | `INTEGER` | `INTEGER` / `BIGINT` | `INT` / `BIGINT` | `INT` / `BIGINT` | `NUMBER(10)` / `NUMBER(19)` |
| `float` | `REAL` | `DOUBLE PRECISION` | `DOUBLE` | `FLOAT` | `BINARY_DOUBLE` |
| `Decimal` | `DECIMAL(m,p)` | `NUMERIC(m,p)` | `DECIMAL(m,p)` | `DECIMAL(m,p)` | `NUMBER(m,p)` |
| `str` | `VARCHAR(n)` / `TEXT` | `VARCHAR(n)` / `TEXT` | `VARCHAR(n)` / `LONGTEXT` | `NVARCHAR(n)` / `NVARCHAR(MAX)` | `VARCHAR2(n CHAR)` / `CLOB` |
| `bool` | `INTEGER` | `BOOLEAN` | `TINYINT(1)` | `BIT` | `NUMBER(1)` |
| `datetime` | ISO text | `TIMESTAMPTZ` | `DATETIME(6)`, in UTC | `DATETIMEOFFSET` | `TIMESTAMP WITH TIME ZONE` |
| `date` / `time` | ISO text | `DATE` / `TIME` | `DATE` / `TIME(6)` | `DATE` / `TIME` | `DATE` / `VARCHAR2(18)` |
| JSON | `TEXT` | `JSONB` | `JSON` | `NVARCHAR(MAX)` | `CLOB` |
| `bytes` | `BLOB` | `BYTEA` | `LONGBLOB` | `VARBINARY(MAX)` | `BLOB` |
| `UUID` | `TEXT` | `UUID` | `CHAR(36)` | `UNIQUEIDENTIFIER` | `VARCHAR2(36)` |

#### Class methods

These exist on the class only; calling one on an instance raises `AttributeError`.

| Method | Behavior |
|---|---|
| `Model.where(*conditions, **equal) -> Query` | The query. `Model.where()` is every row. |
| `Model.get(pk)` / `Model.get(*conditions, **equal)` | The one matching instance. None: `Model.NotFound`. Several: `Model.MultipleFound`. |
| `Model.all() -> list` | Every row. |
| `Model.create(**fields)` | `Model(**fields).save()`. |
| `Model.insert(*rows) -> list` | Validates and inserts instances or dicts in one transaction (one `INSERT` per row), fills in keys, returns the instances. |
| `Model.upsert(values, /, *, conflict, update=None)` | See [Upsert](#upsert). Returns the instance as stored. |
| `Model.using(db) -> Query` | A query on `db` instead of the bound database. |

#### Instances

| API | Behavior |
|---|---|
| `Model(**fields)` | Unsaved instance. Accepts field names and `<ref>_id`. Unknown name: `TypeError("Book has no field(s) titel")`. |
| `obj.save(db=None) -> obj` | Validates. A new object is inserted and gets its key. A loaded object is updated: only the columns assigned since it was loaded, plus JSON columns and `auto_now` columns. Nothing assigned and no such columns: no statement. There is no `update_fields`. |
| `obj.delete(db=None)` | `DELETE` by primary key. Cascades are the database's foreign keys. |
| `obj.refresh() -> obj` | Reloads all fields, forgets loaded relations. `NotFound` if the row is gone. |
| `obj.pk` | The primary key value, `None` before the first save. |
| `obj.to_dict()` | `{attribute: value}` for every column; a reference appears as `author_id`. `c.json(obj)` uses it. Includes every column: do not send secrets. |
| `obj.full_clean()` | Validates without saving; raises `ValidationError`. |
| `a == b` | Same model and same non-`None` key. |

```python
b = Book(title="Fast", price="29.90", author=ann)
assert b.pk is None
b.save()
b.price += 5
b.save()                                             # UPDATE books SET price = ... WHERE id = ...
assert Book.get(b.id).price == decimal.Decimal("34.90")
assert Book.get(title="Fast") == b
rows = Book.insert(Book(title="A", author=ann), {"title": "B", "author": ann})
assert [r.title for r in rows] == ["A", "B"] and all(r.id for r in rows)
assert b.to_dict()["author_id"] == ann.id
for r in rows + [b]:
    r.delete()
try:
    Book.get(999)
except Book.NotFound as e:
    assert str(e) == "no Book matches"
```

#### Upsert

`Model.upsert(values, /, *, conflict, update=None)` runs one statement that inserts the row, or updates the row that already has the `conflict` values. It returns the row as it is afterwards.

- `values`: a dict of fields, validated as a new row.
- `conflict`: column objects or names. They must be the primary key, a `unique` column or one `__unique_together__` group; otherwise `ValueError` before any SQL.
- `update=None`: on a match, set every given field but the conflict columns. `update=[Author.name]`: only these. `update=()`: change nothing and return the existing row (this replaces `get_or_create`).
- `auto_now` columns are set on a match; `auto_now_add` only on insert.
- SQL: PostgreSQL and SQLite `INSERT ... ON CONFLICT (cols) DO UPDATE / DO NOTHING`; MySQL `INSERT ... ON DUPLICATE KEY UPDATE` (matches on any unique key of the table); SQL Server and Oracle `MERGE`.

```python
a = Author.upsert({"email": "ann@example.com", "name": "Ann B."}, conflict=[Author.email])
assert a.id == ann.id and a.name == "Ann B."
a = Author.upsert({"email": "ann@example.com", "name": "ignored"}, conflict=["email"], update=())
assert a.name == "Ann B."
Author.upsert({"email": "ann@example.com", "name": "Ann"}, conflict=[Author.email], update=[Author.name])
try:
    Author.upsert({"email": "x@example.com", "name": "Ann"}, conflict=[Author.name])
except ValueError as e:
    assert "no unique key on (name)" in str(e)
```

#### Schema helpers (no migration files)

| Function | Behavior |
|---|---|
| `migrate(models, db=None, dry_run=False) -> list[str]` | Creates missing tables, adds missing columns and adds their indexes. Link tables of `ManyToMany` fields are included. Tables are created in foreign-key order (a cycle raises `ValueError`). It never drops, renames or alters anything. Adding a `NOT NULL` column to an existing table needs a constant default, or it raises `ValueError`. It returns the SQL statements, and runs them unless `dry_run`. They run in one transaction on PostgreSQL, SQLite and SQL Server. `db` defaults to the database the first model is bound to. Calling it with no models and no `db` raises `RuntimeError`. It is safe to run on every start. |
| `diff(models, db=None) -> dict` | Returns `{"missing_tables": [table, ...], "missing_columns": {table: [col, ...]}, "extra_columns": {table: [col, ...]}}`, plus `"missing_foreign_keys": {table: [col, ...]}` only when a foreign key column has no constraint in the database. It reports only and changes nothing. |
| `drop_tables(models, db=None) -> None` | Drops the tables that exist, dependents first. It destroys data and is meant for tests. |
| `create_table_sql(model, dialect, table=None) -> list[str]` | Returns the `CREATE TABLE` and `CREATE INDEX` statements for a model. Pass `db.dialect`. |

```python
from hayabusa.db import diff, drop_tables
class Note(Model):
    text: str
db.bind(Note)
assert migrate([Note], dry_run=True) == ['CREATE TABLE "notes" ("id" INTEGER PRIMARY KEY AUTOINCREMENT, "text" TEXT NOT NULL)']
migrate([Note])
assert diff([Note]) == {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}
drop_tables([Note])
assert diff([Note])["missing_tables"] == ["notes"]
```

### Queries

`Query` is immutable: every builder returns a new query. `Book.where(...)` gives instances; `db.table(...)` and any query after `.select(...)` give dicts.

#### Builders

| Method | Behavior |
|---|---|
| `.where(*conditions, **equal)` | `AND` of all conditions. `name=value` is an equality on a field of the model (or a plain column of the table). Calls accumulate. A string or other non-condition raises `TypeError`; an unknown keyword raises `ValueError`. |
| `.order(*keys)` | Column objects, `-Book.price`, `Book.price.desc()`, `.asc()`, names as strings (`"title"`, `"-price"`, or the name of a `select()` column), or `sql(...)`. Replaces earlier ordering. |
| `.limit(n)`, `.offset(n)` | |
| `.distinct()` | `SELECT DISTINCT`. |
| `.select(*columns, **named)` | Rows become dicts keyed by column name, or by the keyword. A function or expression must be named (`n=fn.count()`), else `TypeError`. With an aggregate (`count`, `sum`, `avg`, `min`, `max`) present, the other columns become the `GROUP BY`. |
| `.group(*columns)` | Explicit `GROUP BY`, for grouping by a column that is not selected. |
| `.having(*conditions)` | Conditions on groups: `having(fn.count() > 1)`. |
| `.include(*relations)` | Model queries. Loads relations with the query: `Book.author`, `Book.author.publisher` (references: one `JOIN`), `Author.books`, `Book.tags` (to-many: one extra query; one step only). A string raises `TypeError`. |
| `.lazy()` | Model queries. `obj.<reference>` loads on first access instead of raising `NotLoaded`. |
| `.join(table, on=...)`, `.left_join(table, on=...)` | Table queries only. See [Queries on tables](#queries-on-tables-dbtablename). |
| `.using(db)` | Run on another database. |
| `.all_rows()` | Allows `update()`/`delete()` without a condition. |

#### Running

| Method | Returns |
|---|---|
| `.all()` | `list` of rows. |
| iteration | The same rows; each `for` runs the query again. |
| `.first()` | First row or `None`. |
| `.one()` | The only row; `NotFound` / `MultipleFound` otherwise. |
| `.get(pk)` / `.get(*conditions, **equal)` | `where(...).one()`. |
| `.scalar()` | First column of the first row (after `select()`), or `None`. |
| `.count()` | `COUNT` in the database. Counts each row once, also across to-many joins. |
| `.exists()` | `bool`. |
| `.sql()` | `(sql, params)`. |
| `bool(q)`, `len(q)`, `q[0]`, `q[:5]` | `TypeError`. Use `.exists()`, `.count()`, `.first()`, `.limit(5).all()`. |

#### Writing

| Method | Behavior |
|---|---|
| `.update(values=None, /, **more) -> int` | One `UPDATE` for all matching rows; returns the row count. Values are validated (`ValidationError`), `auto_now` columns are set, expressions compute in the database (`price=Book.price * 2`). Nothing to set: `ValueError`. Does not touch loaded instances. |
| `.delete() -> int` | One `DELETE`; returns the row count. |
| `.create(**fields)`, `.insert(*rows)`, `.upsert(...)` | As the class methods. On a relation query (`ann.books.create(...)`) the owner is filled in. |

`update()` and `delete()` on a query with no condition and no limit raise `ValueError("update() without a condition would change every row: add where(...), or say so with .all_rows().update()")`.

```python
q = Book.where(Book.price < 100)
assert [b.title for b in q.order(-Book.price)] == ["Zig", "Go"]
assert [b.title for b in q.order("title").limit(1).all()] == ["Go"]
assert q.count() == 2 and q.exists() and Book.where(title="none").first() is None
assert Book.where(title="Go").update(price=Book.price + 1) == 1
assert Book.get(title="Go").price == decimal.Decimal("13.50")
Book.where(title="Go").update({"price": "12.50"})
for bad in (lambda: bool(q), lambda: q[0], lambda: Book.where("price < 3")):
    try:
        bad()
    except TypeError:
        pass
    else:
        raise AssertionError
try:
    Book.where().delete()
except ValueError as e:
    assert "without a condition" in str(e)
```

#### Conditions

`Book.price` (class attribute) is a column. Paths follow relations: `Book.author.name`, `Book.tags.name`, `Author.books.price`; the joins are added. A misspelt name raises `AttributeError`.

| Expression | SQL |
|---|---|
| `c == v`, `c != v` | `=`, `<>`; with `None`: `IS NULL`, `IS NOT NULL` |
| `c < v`, `c <= v`, `c > v`, `c >= v` | same |
| `c.in_(list)` | `IN (...)`; an empty list matches nothing |
| `c.in_(query.select(one_column))` | `IN (SELECT ...)` |
| `c.between(a, b)` | `BETWEEN`, inclusive |
| `c.is_null()` | `IS NULL` |
| `c.contains(s)`, `c.startswith(s)`, `c.endswith(s)` | `LIKE`; `%` and `_` in `s` are literal. Case-sensitive on PostgreSQL, SQLite, Oracle; collation decides on MySQL, SQL Server |
| `c.icontains(s)`, `c.istartswith(s)`, `c.iendswith(s)`, `c.iexact(s)` | case-insensitive |
| `a & b`, `a \| b`, `~a` | `AND`, `OR`, `NOT` |
| `c + v`, `c - v`, `c * v`, `c / v` | arithmetic; `v` may be a column |
| `fn.<name>(*args, distinct=False)` | SQL function `NAME(...)`; `fn.count()` is `COUNT(*)` |
| `sql("...", **params)` | anything else |

- `and`, `or`, `not`, `in` on conditions raise `TypeError`.
- `&` and `|` bind tighter than comparisons: bracket each comparison.
- `!=` does not match `NULL` rows; add `| c.is_null()`.
- A condition through a to-many relation returns the row once per match: add `.distinct()`.
- A model instance as a value means its key.

```python
B = Book
assert B.where((B.price < 13) | B.title.startswith("Z")).count() == 2
assert B.where(~B.title.icontains("ZIG"), B.price.between(1, 100)).get().title == "Go"
assert B.where(B.published == None).count() == 2      # noqa: E711    IS NULL
assert B.where(B.id.in_([])).count() == 0
anns = Author.where(name="Ann").select(Author.id)
assert B.where(B.author_id.in_(anns)).count() == 2
assert [a.name for a in Author.where(Author.books.price > 1).distinct()] == ["Ann"]
assert B.where(author=ann, title="Go").exists()
try:
    B.where(B.price < 10 or B.price > 20)
except TypeError as e:
    assert "no truth value" in str(e)
```

#### Selecting columns and aggregates

```python
assert Book.where().select(Book.title, writer=Book.author.name).order("title").first() == {"title": "Go", "writer": "Ann"}
assert Book.where().select(n=fn.count(), top=fn.max(Book.price)).one() == {"n": 2, "top": decimal.Decimal("30.00")}
rows = Book.where().select(Book.author.name, total=fn.sum(Book.price)).having(fn.count() > 1).order("-total").all()
assert rows == [{"name": "Ann", "total": decimal.Decimal("42.50")}]            # grouped by author name
assert Book.where().select(top=fn.max(Book.price)).scalar() == decimal.Decimal("30.00")
assert Author.where().select(n=fn.count(Author.books.id, distinct=True)).scalar() == 2
assert Book.where().select(t=fn.lower(Book.title)).order("t").first() == {"t": "go"}
```

- `sum`, `min`, `max` of a model column come back in the column's Python type. `avg` of a `Decimal` column is a `Decimal`.
- Two selected columns with the same name raise `ValueError`: name one with a keyword.

### Relations

#### `ref(backref=None, on_delete="cascade", **options)`

`author: Author = ref(backref="books")`. The column is `author_id`, indexed, with a foreign-key constraint.

| Argument | Meaning |
|---|---|
| annotation | The target model or its name as a string. `| None` makes it optional. |
| `backref` | Name of the query on the target (`ann.books`). Default `<model>_set` (`book_set`). `"+"`: none. |
| `on_delete` | `"cascade"`, `"set null"` (needs `| None`), `"restrict"`, `"no action"`. Enforced by the database. |
| options | `default`, `unique` (`unique=True` makes it one-to-one), `index`. |

- `obj.author_id`: the key; always available; assignable.
- `obj.author`: the instance. Raises `NotLoaded` unless the query used `.include(Book.author)` or `.lazy()`, the value is `NULL` (gives `None`), or you assigned it. Assigning an unsaved instance raises `ValueError`.
- `ann.books`: a `Query` of the books whose author is `ann`: `ann.books.where(...)`, `.count()`, `.create(title=...)`.

#### `many(backref=None, table=None)`

`tags: list[Tag] = many(backref="books")`. A link table (`books_tags`, or `table=`) holds the pairs; `migrate()` creates it. `book.tags` and `tag.books` are queries with extra methods:

| Method | Behavior |
|---|---|
| `.add(*objs)` | Link instances or keys; existing links are skipped. |
| `.remove(*objs)` | Unlink. |
| `.set(objs)` | Make the links exactly these. |
| `.clear()` | Unlink all. |
| `.create(**fields)` | Create the target row and link it. |

```python
python, web = Tag.create(name="python"), Tag.create(name="web")
go.tags.add(python, web.id)
go.tags.remove(web)
assert [t.name for t in go.tags.all()] == ["python"]
assert [b.title for b in python.books.all()] == ["Go"]
assert Book.where(Book.tags.name == "python").get() == go
assert ann.books.where(Book.price > 20).get().title == "Zig"
```

#### Loading related rows

```python
books = Book.where().include(Book.author).order(Book.id).all()       # one query, JOIN
assert books[0].author.name == "Ann"
authors = Author.where().include(Author.books).all()                 # two queries
assert sorted(b.title for b in authors[0].books) == ["Go", "Zig"]
from hayabusa.db import NotLoaded
try:
    Book.get(go.id).author
except NotLoaded as e:
    assert str(e) == "Book.author is not loaded: add .include(Book.author) to the query, or .lazy() to load on access"
assert Book.where(id=go.id).lazy().one().author == ann               # loads on access
```

### Queries on tables: `db.table(name)`

`db.table("books")` or `db.table("books b")` is a `Query` on a table by name. Rows are dicts. All builders, run methods and write methods above apply, except `include()` and `lazy()`.

- **Names** are strings: `"title"`, `"b.title"`, `"*"`, `"b.*"`, `"b.title AS t"`, `"public.books"`. They are checked and quoted; anything else raises `ValueError`.
- **Columns in conditions:** `q["price"]` (a column of that table query), `ident("a.name")`, or `where(name=value)`. Same operators as model columns.
- **Joins:** `.join("authors a", on="a.id = b.author_id")` (two names), or `on=` any condition. `.left_join(...)` likewise. `table` may be another table query.
- **Types:** when a model bound to this database has the table, values go in and come back as through that model. A column name shared by two joined tables, a computed column, and tables without a model are untyped (driver values).
- **Writes** take `where()` only; with `limit()`, `join()` or `select()` they raise `TypeError`. `insert(*dicts, **row)` and `upsert(values, conflict=[names], update=None)` return a row count, not keys, and `upsert` cannot check that `conflict` is a unique key.
- `*` over a join with duplicate column names raises `ValueError`: select the columns.

```python
books = db.table("books b")
rows = books.join("authors a", on="a.id = b.author_id").where(books["price"] < 20) \
    .select("b.title", "a.name AS author").all()
assert rows == [{"title": "Go", "author": "Ann"}]
assert db.table("books").where(title="Go").one()["price"] == decimal.Decimal("12.50")   # typed by Book
assert db.table("books").select("author_id", n=fn.count()).order("-n").all() == [{"author_id": 1, "n": 2}]
tags = db.table("tags")
assert tags.insert({"name": "a"}, {"name": "b"}) == 2
assert tags.where(name="a").update(name="c") == 1
assert tags.upsert({"name": "c"}, conflict=["name"], update=()) == 0
assert tags.where(ident("name").in_(["b", "c"])).delete() == 2
try:
    db.table("tags; DROP TABLE tags").all()
except ValueError:
    pass
```

### Exceptions

All are importable from `hayabusa.db`.

| Exception | Base | Raised when |
|---|---|---|
| `DbError` | `Exception` | Root of everything below. By itself: the driver refused a statement (syntax error, missing table, lock timeout). The message is the driver's. |
| `NotFound` | `DbError` | `get()`, `one()` or `refresh()` found no row. `Model.NotFound` is a per-model subclass. |
| `MultipleFound` | `DbError` | `get()` or `one()` found several rows. `Model.MultipleFound` is a per-model subclass. |
| `Conflict` | `DbError` | A unique, foreign-key, not-null or check constraint refused a write. |
| `Unavailable` | `DbError` | Connect failed, the connection dropped, or no pooled connection came free in `pool_timeout`. |
| `NotLoaded` | `DbError` | A reference was read that the query did not load. |
| `ValidationError` | `DbError`, `ValueError` | A model refused a value before any SQL. `.errors` is `{field: message}` with every failing field. |
| `PreconditionFailed` | `DbError` | A migration precondition is false with `on_fail="halt"`. |

Programming mistakes are built-in exceptions: `ValueError` (bad name, parameter mismatch, unconditioned update/delete, upsert on a non-unique key, unknown URL scheme), `TypeError` (not a condition, query as truth value, unnamed function in `select()`, reserved field name, `bind([list])`), `AttributeError` (unknown column, class method on an instance), `RuntimeError` (unbound model), `ImportError` (driver not installed).

```python
from hayabusa.db import Conflict, DbError, NotFound, ValidationError
try:
    Author.create(name="Dup", email="ann@example.com")
except Conflict as e:
    assert isinstance(e, DbError)
try:
    Book.create(title=5, author=ann)
except ValidationError as e:
    assert e.errors == {"title": "must be a string"} and isinstance(e, ValueError)
assert issubclass(Book.NotFound, NotFound)

def on_error(err, c):                       # register with @app.onError
    if isinstance(err, ValidationError):
        return c.json({"errors": err.errors}, 422)
    if isinstance(err, NotFound):
        return c.json({"error": "not found"}, 404)
    if isinstance(err, Conflict):
        return c.json({"error": "conflict"}, 409)
    raise err
```

### Migrations

There are two ways to manage the schema:

1. `migrate(models)` creates missing tables and columns, and that is all it does. See [Schema helpers](#schema-helpers-no-migration-files).
2. **Migration files** cover renames, drops, type changes and data changes. Applied migrations are recorded by name in the table `orm_migrations`, with columns `name` (primary key, at most 200 characters), `applied` (a datetime) and `ran` (a bool; false means `mark_ran` recorded it without running it). Each migration runs once per database.

#### CLI

The CLI runs as `hayabusa ...`, or as `python -m hayabusa ...`. Run it in the project folder. It needs a `models.py` that defines `db = Database(url)` and calls `db.bind(...)`. The models are `db.models`, and files go in `./migrations/`.

| Command | Behavior |
|---|---|
| `hayabusa makemigrations [name]` | Writes `migrations/NNNN_<name>.py` from the difference between `db.models` and the schema the existing files build. The name defaults to `initial`, or `auto` when files already exist. It needs no database. It prints `no changes: models.py matches migrations/` when there is nothing to do. |
| `hayabusa makemigrations --empty [name]` | Writes a file with empty `up` and `down` lists. The name defaults to `data`. |
| `hayabusa migrate` / `hayabusa migrate up [rev]` | Applies every pending file in file-name order, stopping after `rev` when given. `rev` is a full name or a unique prefix such as `0003`. It prints `applied <name>`, or `nothing to do`. |
| `hayabusa migrate down [rev]` | Without `rev`, reverts the last applied file. With `rev`, reverts every file after `rev`, and `rev` stays applied. `base` reverts all files. It prints `reverted <name>`. |
| `... --sql` | Added to `migrate`, `migrate up` or `migrate down`: prints `-- <name>` and the SQL for each migration, and runs nothing. Preconditions are not checked. |
| `hayabusa migrate check` | Exits with status 1 and prints the reason if any of these is true: the models have changes that no file holds, a file is not applied, or every file is applied but `diff()` still finds missing tables, missing columns or extra columns. Otherwise it prints `up to date` and exits with status 0. |

Errors (`ValueError`, `DbError`, `PreconditionFailed`) exit with status 1 and the message `hayabusa <command>: <message>`.

#### Migration file format

```python
# migrations/0002_add_slug.py   (as written by makemigrations)
"""add_slug"""
from hayabusa import db

t_books = db.table('books', {
    'id': db.AutoField(),
    'title': db.Text(max_length=200, index=True),
    'slug': db.Text(max_length=200, null=True),
    'author_id': db.ForeignKey(db.table('authors', {'id': db.AutoField()})),
})

up = [
    db.CreateTables(t_books),
]

down = [
    db.DropColumn('books', 'slug'),
]
```

A migration file is a module. Its stem, the file name without `.py`, is the migration name. It is run with `runpy` and may set four names:

| Name | Default | Meaning |
|---|---|---|
| `up` | `()` | A list of operations. |
| `down` | `None` | A list of operations that undo `up`. `None` means the migration cannot be reverted. |
| `pre` | `()` | A list of preconditions. |
| `on_fail` | `"halt"` | `"halt"`, `"skip"` or `"mark_ran"`. |

- Files are sorted by name. Files starting with `_` or `.` are ignored. New files are numbered one past the highest 4-digit prefix.
- `table(name, columns, unique=())` freezes a table definition so that the file keeps its meaning after the model changes. `columns` maps column names to fields. A `ForeignKey` key must end in `_id`, or `ValueError` is raised. `unique` lists the column groups of `__unique_together__`. The result can stand in for a model in every operation.
- **What `makemigrations` detects:** new and dropped tables, new and dropped columns, `index` added or removed, and changes to type, `max_length`, `max_digits`/`places`, `tz`, `null` or `unique` (emitted as `AlterColumn`). A `unique` change is applied only on SQLite.
- **What it does not detect:**
  - Renames. They appear as a drop plus an add, which loses data. Replace the pair with `RenameColumn` or `RenameTable`.
  - `__unique_together__` changes.
  - `default` changes.
  - Anything that `RunSQL` or `RunPython` did.
- A new `NOT NULL` column without a constant default makes `makemigrations` raise `ValueError`.
- Edit generated files freely until they have run somewhere. After that, add new files instead.

#### Operations

Every operation takes a model class or an `table(...)`. Where noted, it also takes a table name as a string.

| Operation | Effect |
|---|---|
| `CreateTables(*models)` | Does what `migrate()` does for these models: creates missing tables and adds missing columns and indexes. |
| `RenameColumn(model_or_table, old, new)` | Renames a column and keeps its data. On SQL Server it uses `sp_rename`. |
| `DropColumn(model_or_table, column)` | Drops the column, and its `ix_` index first on SQLite and SQL Server. **This destroys the column's data.** |
| `AlterColumn(model, field_name)` | Sets the column's type and nullability to match the field. On SQLite it runs `RebuildTable(model)`. |
| `RenameTable(old, new)` | Renames a table. Both arguments take a model, a `table()` or a name. |
| `DropTable(model_or_table)` | **Destroys the table and its data.** |
| `AddIndex(model, *field_names, unique=False, name=None)` | `CREATE [UNIQUE] INDEX`. The default name is `ix_` or `ux_`, then `<table>_<cols>`, cut to 30 characters. |
| `DropIndex(model_or_table, *column_names, unique=False, name=None)` | Drops an index named the same way as `AddIndex` names them. |
| `RunSQL(sql, **params)` | Runs the SQL through `db.sql(sql, **params).run()`, so `:name` parameters work. `sql` is a string, a list of strings, or a dict keyed by dialect name with `"*"` as the fallback. When neither key matches, it raises `ValueError`. |
| `RunPython(fn)` | Calls `fn(db)`. Query with `Model.using(db)`. `--sql` shows it as `-- python: fn`. |
| `RebuildTable(model, renames=None)` | Creates `_new_<table>` from the model, copies the shared columns (`renames={new_col: old_col}`), fills new columns with their constant defaults, drops the old table, renames the new one and adds the indexes again. A new `NOT NULL` column without a constant default raises `ValueError`. |

Every operation implements `op.sql(db) -> list[str]` and `op.run(db)`. To write a custom operation, subclass `Operation` (not exported in `__all__`) and implement `sql`. To make `makemigrations` account for the change, also implement `state`.

#### Preconditions

A precondition is any callable `fn(db) -> bool`. These are built in:

| Precondition | True when |
|---|---|
| `TableExists(model_or_table)` | The table exists. |
| `ColumnExists(model_or_table, column)` | The column exists. Case is ignored. |
| `SQLCheck(sql, expect)` | The first value of the first row equals `expect`. `sql` is raw SQL with no parameters. |
| `Not(pre)` | `pre` is false. |

When a precondition is false, `on_fail` decides what happens:

| `on_fail` | Effect |
|---|---|
| `"halt"` | Raises `PreconditionFailed`. This migration and the later ones do not run. |
| `"skip"` | Logs a warning and leaves the migration pending. It is checked again on the next run. |
| `"mark_ran"` | Records the migration as applied with `ran=False`, without running it. A later `downgrade` only deletes the record. |

#### Python API

| Function | Behavior |
|---|---|
| `Migration(name, *operations, down=None, pre=(), on_fail="halt")` | A migration defined in code. `name` must be 1 to 200 characters. A bad `on_fail` raises `ValueError`. |
| `upgrade(migrations, db, dry_run=False, to=None)` | Takes a list of `Migration` objects, or a folder path. Applies the pending migrations in order and returns the list of names applied, including `mark_ran` ones. With `dry_run` it returns `{name: [sql, ...]}` and runs nothing. `to` stops after that migration (a name or a unique prefix). `db` is required: `None` raises `RuntimeError`. Duplicate names raise `ValueError`. |
| `apply_migrations` | An alias of `upgrade`. |
| `downgrade(migrations, db, dry_run=False, to=None)` | Reverts migrations newest first by running their `down` operations, and returns the names reverted (with `dry_run`, `{name: [sql]}`). With `to=None` it reverts only the last applied migration. `to=name` reverts the migrations after `name`. `to="base"` reverts all. If any target has `down=None`, it raises `ValueError` before running anything. |
| `make_migration(models, name=None, path="migrations", dry_run=False, empty=False)` | Writes the next file and returns its path. Returns `None` when nothing changed. With `dry_run` it returns the file text and writes nothing. `empty=True` writes empty lists. |
| `MIGRATION_LOCK_WAIT` | `600.0`. The seconds `upgrade` and `downgrade` wait for another process's migration lock. |

How migrations run:

- **Atomicity:** each migration runs in its own transaction on PostgreSQL, SQLite and SQL Server, so it applies fully or not at all. On MySQL and Oracle, DDL commits immediately, so a failure can leave a migration half applied.
- **SQLite and foreign keys:** foreign-key enforcement is turned off while a migration runs, so that table rebuilds do not cascade. `PRAGMA foreign_key_check` runs at the end. A violation raises `Conflict` and rolls the migration back.
- **Locking:** PostgreSQL (advisory lock), MySQL (`GET_LOCK`) and SQL Server (`sp_getapplock`) take a lock, so processes that migrate at the same time take turns. SQLite and Oracle have no lock: run migrations from one process there.

```python
import os
from hayabusa.db import (
    ColumnExists, downgrade, DropTable, make_migration, Migration, Not, RenameColumn, RunPython, RunSQL, SQLCheck,
    TableExists, upgrade,
)
db2 = Database("sqlite:///mig.db")
path = make_migration([Author, Tag, Book], path="mig")      # writes mig/0001_initial.py
assert os.path.basename(path) == "0001_initial.py"
assert make_migration([Author, Tag, Book], path="mig") is None
assert upgrade("mig", db2, dry_run=True)["0001_initial"][0].startswith('CREATE TABLE "authors"')
assert upgrade("mig", db2) == ["0001_initial"]
assert upgrade("mig", db2) == []

code = [
    Migration("0001_scratch", RunSQL("CREATE TABLE scratch (code TEXT PRIMARY KEY, n INTEGER)"),
                  down=[DropTable("scratch")]),
    Migration("0002_seed", RunSQL("INSERT INTO scratch (code, n) VALUES (:c, :n)", c="a", n=1),
                  down=[RunSQL("DELETE FROM scratch WHERE code = :c", c="a")],
                  pre=[TableExists("scratch"), Not(SQLCheck("SELECT COUNT(*) FROM scratch", 1))]),
    Migration("0003_rename", RenameColumn("scratch", "n", "qty"),
                  down=[RenameColumn("scratch", "qty", "n")],
                  pre=[ColumnExists("scratch", "n")], on_fail="mark_ran"),
    Migration("0004_py", RunPython(lambda db: db.sql("UPDATE scratch SET qty = qty + 1").run())),
]
assert upgrade(code, db2, to="0003") == ["0001_scratch", "0002_seed", "0003_rename"]
assert upgrade(code, db2) == ["0004_py"]
assert db2.sql("SELECT qty FROM scratch").scalar() == 2
try:
    downgrade(code, db2)                       # 0004 has no down
except ValueError as e:
    print(e)                                       # migration 0004_py has no down operations: it cannot be reverted
assert downgrade(code[:3], db2, to="0001") == ["0003_rename", "0002_seed"]
```

### Pitfalls

1. **Every database call blocks.** Put `@threaded` on every handler that queries.
2. **`db.bind(A, B)`, not `db.bind([A, B])`.** Unbound models raise `RuntimeError`.
3. **No Django-style API.** No `filter`, `objects`, `__lt` lookups, `Q`, `F`, slicing. Use `Book.where(Book.price < 20)`.
4. **Bracket comparisons** joined by `&` or `|`. Never use `and`/`or`/`not`/`in` on columns.
5. **`book.author` needs `.include(Book.author)`** (or `.lazy()`); otherwise `NotLoaded`. `book.author_id` is always there.
6. **`if query:` raises.** Use `.exists()`; load with `.all()`.
7. **`update()`/`delete()` need a condition**, or `.all_rows()`.
8. **`select()` returns dicts**, and functions in it need a name.
9. **`!=` skips `NULL`s**; to-many conditions repeat rows (add `.distinct()`).
10. **Paginate with `order()`**, `limit()` and `offset()`; without `order()` the row order is undefined.
11. **Strict types:** `bool` fields need a real `bool`; `int` refuses `bool` and text; `datetime` needs an aware value; `date` refuses a `datetime`. Convert form values first.
12. **`save()` writes only assigned columns.** Changing a JSON value in place is written too; `save()` of a row deleted elsewhere updates nothing and raises nothing.
13. **Upsert needs a unique key** on `conflict`; on MySQL it matches any unique key of the table.
14. **Never pass a request body to `create(**body)`**: pick fields or parse with a schema. `to_dict()` returns every column.
15. **SQLite has one writer.** Keep transactions short; `database is locked` after `timeout` seconds otherwise.
16. **Native SQL:** parameters with `:name`, never f-strings; table and column names from variables through `ident()`.
