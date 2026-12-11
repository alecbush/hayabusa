# hayabusa API reference: hayabusa.db (database and models)

Part of the hayabusa agent skill (see SKILL.md). Generated from the source and checked by running every example.

## Database and models (hayabusa.db)

```python
from hayabusa.db import Database, Model, Text, Q, F    # and the rest: every name below is in hayabusa.db
```

The ORM supports SQLite (stdlib `sqlite3`), PostgreSQL (`psycopg` 3), MySQL/MariaDB (`pymysql`, or `mysqlclient` as a fallback), SQL Server (`pyodbc`) and Oracle (`oracledb`). Only the driver for the URL scheme you use is imported, and only when the first connection opens. Every value goes to the database as a bound parameter. Identifiers come only from model definitions and are always quoted.

The examples below run in order in one Python session. Each one uses the names that earlier examples define. They were tested on SQLite 3.53 and Python 3.13. Most use `db`, `Author`, `Tag` and `Book` from [Quick start](#quick-start).

### Quick start

```python
import datetime, decimal
from hayabusa.db import Database, Date, DateTime, Decimal, ForeignKey, JSON, ManyToMany, migrate, Model, Text

db = Database("sqlite:///app.db")           # file app.db in the current directory

class Author(Model):
    name = Text(max_length=100)
    email = Text(max_length=200, unique=True)
    joined = DateTime(auto_now_add=True)

class Tag(Model):
    name = Text(max_length=30, unique=True)

class Book(Model):
    title = Text(max_length=200, index=True)
    price = Decimal(10, 2, default=0)
    published = Date(null=True)
    author = ForeignKey(Author, related_name="books", on_delete="CASCADE")
    tags = ManyToMany(Tag, related_name="books")
    meta = JSON(default=dict)

db.bind([Author, Tag, Book])     # these models (and the Book.tags link table) now use db
migrate([Author, Tag, Book]) # CREATE TABLE / ADD COLUMN for whatever is missing; never drops

ann = Author.create(name="Ann", email="ann@example.com")
go = Book.create(title="Go", price="12.50", author=ann)
Book.create(title="Zig", price=30, author=ann)
assert [b.title for b in Book.filter(price__lt=20, author__name__icontains="an")] == ["Go"]
assert db.query("SELECT title FROM books WHERE price < :max", max=20) == [{"title": "Go"}]
```

### Database

```python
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
- An unknown scheme raises `KeyError` in `Database()`.
- User name and password are percent-decoded, so `p%40ss` means `p@ss`.
- Defaults when a part is missing:
  - PostgreSQL: host `127.0.0.1`, port 5432, user `postgres`, database `postgres`.
  - MySQL: host `127.0.0.1`, port 3306, charset `utf8mb4`.
  - SQL Server: port 1433.
  - Oracle: port 1521. The DSN is `host:port/service_name`.
- Each new connection is set up as follows:
  - PostgreSQL: autocommit on, session time zone UTC, `statement_timeout` from `query_timeout`, and TCP keepalives on.
  - SQLite: `PRAGMA foreign_keys = ON`, and `PRAGMA journal_mode` as the table below describes. The `sqlite3` connection uses `isolation_level=None`.
  - MySQL, SQL Server and Oracle: autocommit off. The ORM commits after each statement that runs outside `transaction()`.

#### Options

You can give options as URL query parameters (`?max_connections=10`) or as keyword arguments. A keyword argument overrides a query parameter of the same name. Query-parameter values arrive as strings and are converted where needed. Unknown options are ignored.

| Option | Applies to | Default | Meaning |
|---|---|---|---|
| `max_connections` | all | `0` | Maximum connections per process. `0` means one connection per thread that queries, with no limit. With N > 0, a thread holds a connection only while a statement, a `transaction()` block or a migration runs. Between those, another thread can take the connection over. On SQLite, N > 0 also sets `check_same_thread=False`. |
| `pool_timeout` | all | `5` | Seconds to wait for a free connection when all `max_connections` are in use. When the wait runs out, `DatabaseError("no free database connection after 5 s (max_connections=N)")` is raised. |
| `timeout` | SQLite | `5` | The `sqlite3` busy timeout, in seconds: how long a statement waits for a lock that another connection holds. |
| `journal_mode` | SQLite | `"wal"` | `"wal"` sets `PRAGMA journal_mode = WAL`. Any other non-empty value sets `DELETE`. A falsy value, given as a keyword argument (`journal_mode=""`), leaves the journal mode unchanged. In-memory databases are never changed. |
| `connect_timeout` | PostgreSQL, MySQL, SQL Server | `5` | Connect timeout in seconds. On PostgreSQL it is rounded and raised to at least 2. On SQL Server it is passed to `pyodbc` as `timeout`. Oracle ignores it. |
| `query_timeout` | PostgreSQL | `10` | The server cancels any statement that runs longer than this many seconds (`statement_timeout`). `0` disables the limit. The same value sets the TCP keepalive idle time. Other databases have no statement timeout. |
| `sslmode` | PostgreSQL | `"disable"` | Passed to libpq: `disable`, `require`, `verify-ca`, `verify-full`, and so on. |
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

#### `db.bind(models) -> None`

`bind()` makes each model in the iterable use this database. It also binds the link tables of the models' `ManyToMany` fields. A model uses one database at a time: binding it to another database moves it, but the model stays listed in the old database's `.models`. Call `bind()` at startup, after the models are defined. A query on an unbound model raises `RuntimeError("X is not bound to a database: call db.bind([X])")`. To send one query to another database, use `QuerySet.using(db)` or `save(db=...)` / `delete(db=...)`.

#### Raw SQL

All four methods take SQL with `:name` placeholders and keyword arguments for the values.

| Method | Returns |
|---|---|
| `db.query(sql, **params)` | A list of dicts, one per row. Keys are the column names the driver reports. Returns `[]` when there are no rows. |
| `db.query_one(sql, **params)` | The only row as a dict, or `None` when there are no rows. More than one row raises `MultipleObjectsReturned`. |
| `db.query_value(sql, **params)` | The first column of the only row, or `None` when there are no rows. More than one row raises `MultipleObjectsReturned`. A result that does not have exactly one column raises `ValueError`. |
| `db.execute(sql, **params)` | The driver's `rowcount`: rows changed, or `-1` for DDL on SQLite. |
| `db.execute_raw(sql)` | `None`. It runs the SQL verbatim, with no parameters, no error translation and no commit of its own. |

Rules for `query`, `query_one`, `query_value` and `execute`:

- Only `:name` is a placeholder. A `:name` inside a quoted `'...'` or `"..."` string is left alone, and so are PostgreSQL `::casts` and Oracle `:1`.
- A model instance passed as a value is replaced by its primary key.
- A list or tuple expands to one placeholder per item, for `IN (:ids)`. An empty list raises `ValueError(":ids is an empty list")`.
- A placeholder without a value raises `ValueError("no value for :x")`. A keyword argument that is not in the SQL raises `ValueError(":x not in the SQL")`.
- `query` raises `ValueError` when two result columns have the same name. Alias them with `AS`.
- Values go to the driver unconverted. On SQLite, `decimal.Decimal` is rejected (`DatabaseError: ... type 'decimal.Decimal' is not supported`), so pass `str(d)`. Results are also unconverted: SQLite returns dates, datetimes, UUIDs and decimals stored by the ORM as text or numbers.
- Oracle reports unquoted column names in upper case. `query` keeps them as Oracle reports them. Only `QuerySet.raw` and ORM queries lower-case them.
- Driver errors are raised as `IntegrityError` or `DatabaseError` (see [Exceptions](#exceptions)). `execute_raw` is the exception: it raises the driver's own exception.

```python
rows = db.query("SELECT id, title FROM books WHERE author_id = :a AND price < :max ORDER BY id", a=ann, max=20)
assert rows == [{"id": go.id, "title": "Go"}]
assert db.query_one("SELECT title FROM books WHERE id = :id", id=-1) is None
assert db.query_value("SELECT COUNT(*) AS n FROM books WHERE title IN (:t)", t=["Go", "Zig"]) == 2
assert db.query_value("SELECT ':x' AS s") == ":x"                 # quoted :x is not a parameter
assert db.execute("UPDATE books SET price = price WHERE id IN (:ids)", ids=[go.id]) == 1
db.execute_raw("CREATE TEMP TABLE scratch (x INTEGER)")
try:
    db.query("SELECT :a")
except ValueError as e:
    assert str(e) == "no value for :a"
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
- There is no `atomic` and no isolation-level argument. For a different isolation level, run `db.execute_raw("SET TRANSACTION ...")` first thing inside the block on databases that support it.

```python
try:
    with db.transaction():
        Author.create(name="Tmp", email="tmp@example.com")
        raise RuntimeError("abort")
except RuntimeError:
    pass
assert not Author.filter(email="tmp@example.com").exists()

with db.transaction():
    Author.create(name="Outer", email="outer@example.com")
    try:
        with db.transaction():                       # SAVEPOINT
            Author.create(name="Inner", email="inner@example.com")
            raise ValueError
    except ValueError:
        pass
assert Author.filter(email="outer@example.com").exists()
assert not Author.filter(email="inner@example.com").exists()

@db.transaction()
def rename(author_id, name):
    Author.filter(id=author_id).update(name=name)
rename(ann.id, "Ann")
```

#### Connections, threads and processes

- **Threads:** each thread has its own connection, opened on its first query. You need no lock around queries. With `max_connections=N`, threads share at most N connections per process (see [Options](#options)).
- **Worker processes:** after `os.fork()`, the child drops the connection it inherited, without closing it, and opens a new one on its first query. This uses `os.register_at_fork`. A connection opened in the master process, for example by `migrate()` under `if __name__ == "__main__":` before `app.listen()`, therefore never serves a worker. Spawned workers (Windows, or `HAYABUSA_SPAWN=1`) import the modules again and get their own `Database` objects.
- **Total connections:** by default, one connection per thread that queries. Each worker can open `threads + 1` (65 with the default `threads=64`). Across a deployment that is servers × workers × (threads + 1). Cap it with `max_connections`.
- **Broken connections:** a connection that has dropped is closed and replaced on the next query. The failing statement raises `DatabaseError`. The ORM never retries a statement.
- **Fail fast:** after a connect attempt fails, every connect attempt for the next `FAIL_FAST_SECONDS` seconds (`2.0`) raises `DatabaseError("database unavailable (recent connect failure)")` at once. The failed attempt itself raises the driver's own exception, for example `sqlite3.OperationalError` or `psycopg.OperationalError`, not a `hayabusa.db` exception.
- **`db.close()`** closes the calling thread's connection only. The next query in that thread opens a new connection.

### Models

```python
from hayabusa.db import Int
class Name(Model):
    __table__ = "custom_table"                 # optional
    __unique_together__ = [("a", "b")]         # optional: a list of field-name tuples, each a UNIQUE constraint
    a = Int()
    b = Text(max_length=10)
```

- There is no inner `class Meta`. The only class options are `__table__` and `__unique_together__`.
- **Table name:** the class name in snake case, plural. A `s`, `x`, `z`, `ch` or `sh` ending gets `es`, and any other ending gets `s`: `Book` → `books`, `BookTag` → `book_tags`, `Status` → `statuses`, `Category` → `categorys`. Set `__table__` to choose another name.
- **Primary key:** if no field has `primary_key=True`, the model gets `id = AutoField()`, an auto-increment integer. Otherwise the field with `primary_key=True` is the key. A `ForeignKey` cannot be the primary key (`TypeError`). Composite primary keys are not supported.
- **Inheritance:** a subclass of a model does **not** inherit its parent's fields. Only fields written in the class body count. There are no abstract models.
- **Registry:** models are registered by class name. String references such as `ForeignKey("Author")` resolve by that name. If two models share a class name, the one defined last replaces the other.
- Fields keep their declaration order. The primary key comes first.

#### Field options

Every field takes these keyword arguments:

| Argument | Default | Meaning |
|---|---|---|
| `null` | `False` | Allow `NULL`. When `False`, the column is `NOT NULL`, and saving `None` raises `ValidationError({"f": "is required"})`. |
| `default` | none | A value, or a zero-argument callable that is called once per new instance. Without a default, a missing value is `None`. A mutable value such as `default=[]` is shared by every instance: pass `default=list` instead. `migrate()` only writes a constant `int`, `float`, `str`, `bool` or `Decimal` default into the DDL, and only when it adds a column. Otherwise defaults exist only in Python. |
| `unique` | `False` | Adds a `UNIQUE` column constraint. A unique column gets no separate index. |
| `index` | `False` | Adds `CREATE INDEX ix_<table>_<column>`, with the name cut to 30 characters. |
| `primary_key` | `False` | Makes this field the primary key instead of `id`. |
| `column` | the attribute name | The column name in the database. `ForeignKey` ignores it: its column is always `<name>_id`. |

There are **no** `choices`, `blank`, `validators`, `max_length` (except on `Text`), check-constraint or server-default options. Validate allowed values yourself before you save.

#### Field types

| Field | Extra arguments | Python value | `save()` accepts (validation) | SQLite / PostgreSQL / MySQL column type |
|---|---|---|---|---|
| `AutoField(big=False)` | `big`: BIGINT on PG, MySQL, MSSQL and Oracle | `int` | anything; `None` until inserted | `INTEGER PRIMARY KEY AUTOINCREMENT` / `INTEGER` or `BIGINT GENERATED BY DEFAULT AS IDENTITY` / `INT` or `BIGINT AUTO_INCREMENT` |
| `Int()` | | `int` | `int`, but not `bool` | `INTEGER` / `INTEGER` / `INT` |
| `BigInt()` | | `int` | as `Int` | `INTEGER` / `BIGINT` / `BIGINT` |
| `Float()` | | `float` | `int`, `float` or `Decimal`, but not `bool`; stored as `float` | `REAL` / `DOUBLE PRECISION` / `DOUBLE` |
| `Decimal(max_digits=12, places=2)` | | `decimal.Decimal`, always with `places` decimals | `int`, `float`, `str` or `Decimal`, but not `bool`. It must be finite. It is rounded half-even to `places`, and more than `max_digits` digits in total raises an error | `DECIMAL(m,p)` (NUMERIC affinity, about 15 significant digits exact) / `NUMERIC(m,p)` / `DECIMAL(m,p)` |
| `Text(max_length=None)` | `max_length`: checked on save | `str` | `str` of at most `max_length` characters | `VARCHAR(n)` or `TEXT` / `VARCHAR(n)` or `TEXT` / `VARCHAR(n)`, or `LONGTEXT` (`VARCHAR(255)` when unique or indexed) |
| `Bool()` | | `bool` | `bool` only | `INTEGER` / `BOOLEAN` / `TINYINT(1)` |
| `DateTime(tz=True, auto_now=False, auto_now_add=False)` | see below | `datetime.datetime`, in UTC when `tz=True` | `datetime`, which must be timezone-aware when `tz=True` | ISO text / `TIMESTAMPTZ` or `TIMESTAMP` / `DATETIME(6)` stored as UTC |
| `Date()` | | `datetime.date` | exactly `date`; a `datetime` is rejected | ISO text / `DATE` / `DATE` |
| `Time()` | | `datetime.time` | `time` | ISO text / `TIME` / `TIME(6)` |
| `JSON()` | | `dict`, `list`, `str`, a number, `bool` or `None` | anything that `json.dumps` accepts | `TEXT` / `JSONB` / `JSON` |
| `Bytes()` | | `bytes` | `bytes`, `bytearray` or `memoryview`, stored as `bytes` | `BLOB` / `BYTEA` / `LONGBLOB` |
| `UUID()` | | `uuid.UUID` | a `UUID` or anything that `uuid.UUID(str(v))` parses | `TEXT` / `UUID` / `CHAR(36)` |
| `ForeignKey(to, related_name=None, on_delete="CASCADE")` | see [Relations](#relations) | the attribute gives the related instance; `<name>_id` gives the key | a saved instance, or the key's value | the type of the target's primary key, plus `REFERENCES` |
| `ManyToMany(to, related_name=None, table=None)` | see [Relations](#relations) | an `M2MQuerySet` | not a column | a link table |

- `AutoField` is not listed in `__all__`, but it is public as `AutoField`. Use `id = AutoField(big=True)` for a 64-bit key.
- **`DateTime` arguments:**
  - `tz=True`: values must be timezone-aware. They are stored in UTC and read back as UTC-aware datetimes.
  - `tz=False`: naive datetimes are stored as given.
  - `auto_now_add=True`: set to the current time on the first `save()`. This **overwrites** any value you set.
  - `auto_now=True`: set to the current time on every `save()` and every `QuerySet.update()`.
- **SQL Server and Oracle types:**
  - SQL Server: `Text` is `NVARCHAR(n)` or `NVARCHAR(MAX)` (450 when unique or indexed), `Bool` is `BIT`, `DateTime` is `DATETIMEOFFSET` or `DATETIME2`, `JSON` is `NVARCHAR(MAX)`, `UUID` is `UNIQUEIDENTIFIER`.
  - Oracle: `Text` is `VARCHAR2(n CHAR)` or `CLOB` (4000 when unique or indexed), `Bool` is `NUMBER(1)`, `Time` is `VARCHAR2(18)`, `JSON` is `CLOB`.

```python
import uuid
from hayabusa.db import BigInt, Bool, Bytes, Float, Time, UUID

class Device(Model):
    id = UUID(primary_key=True, default=uuid.uuid4)        # custom primary key
    label = Text(column="device_label", max_length=50)
    seen = DateTime(null=True)
    active = Bool(default=True)
    readings = JSON(default=list)
    blob = Bytes(null=True)
    at = Time(null=True)
    ratio = Float(default=0.0)
    count = BigInt(default=0)

db.bind([Device]); migrate([Device])
d = Device.create(label="probe", seen=datetime.datetime.now(datetime.timezone.utc), at=datetime.time(8, 30))
d2 = Device.get(id=d.id)
assert isinstance(d2.id, uuid.UUID) and d2.seen.tzinfo is datetime.timezone.utc and d2.readings == []
assert Device._meta.table == "devices"
assert Book.get(title="Go").price == decimal.Decimal("12.50")
```

#### Instances

| API | Behavior |
|---|---|
| `Model(**fields)` | Takes field names, or `<fk>_id` for foreign keys. A `ForeignKey` accepts an instance or a raw key. Fields you leave out get their default, or `None`. An unknown name raises `TypeError("Book has no field(s) x")`. Nothing is validated or saved yet. |
| `obj.pk` | The primary key's value, or `None` before the first insert of an `AutoField` model. |
| `obj.save(db=None, update_fields=None) -> obj` | Fills `auto_now` and `auto_now_add` fields, then calls `full_clean()`, which raises `ValidationError`. It then `INSERT`s when the object did not come from the database or `pk is None`, and fills the primary key back in. Otherwise it `UPDATE`s every non-key column, or only the names (or `<fk>_id` attribute names) in `update_fields`. An `UPDATE` of a row that no longer exists changes nothing and raises nothing. `db=` writes to that database, and the instance then stays tied to it. Raises `IntegrityError` and `DatabaseError`, and `RuntimeError` when the model is unbound. |
| `obj.delete(db=None) -> None` | Deletes the row by primary key. The database's foreign-key actions handle cascades. Raises `ValueError` when `pk is None`. The instance keeps its `pk`, and a later `save()` inserts it again. |
| `obj.refresh() -> obj` | Reloads every field from the database and clears the cached foreign-key objects. Raises `Model.DoesNotExist` when the row is gone. |
| `obj.to_dict()` / `obj.as_dict()` | `{attr: value}` for every column field. A foreign key appears as `author_id`. Many-to-many fields and annotations are not included. `c.json(obj)` in handlers uses this method. |
| `obj.full_clean() -> None` | Validates every field (see the table above). The cleaned values are written back to the instance, for example a quantized `Decimal`. Raises `ValidationError` with every failing field at once. |
| `==` / `hash` | Two instances are equal when they have the same class and the same non-`None` primary key. The hash is computed from the class and the primary key. |
| `repr(obj)` | `<Book id=1>` |
| `Model.DoesNotExist`, `Model.MultipleObjectsReturned` | Per-model subclasses of `DoesNotExist` and `MultipleObjectsReturned`. |
| `Model.<query method>` | `Model.all()`, `Model.filter(...)`, `Model.get(...)`, `Model.create(...)`, `Model.upsert(...)` and every other `QuerySet` method except `update` and `delete` start a new `QuerySet` of all rows. Called on an instance they raise `AttributeError("filter() is called on the class: Book.filter(...)")`. A field named like one of them (`count`, `values`, ...) hides that method on its model; `Model.all().count()` still works. There is no `Model.objects`. |

```python
from hayabusa.db import IntegrityError, ValidationError
b = Book(title="Rust", price="9.999", author=ann)    # nothing saved yet
b.save()
assert b.pk is not None and b.price == decimal.Decimal("10.00")     # rounded half-even to 2 places
b.price = 11
b.save(update_fields=["price"])
assert b.to_dict() == {"id": b.id, "title": "Rust", "price": decimal.Decimal("11.00"), "published": None,
                       "author_id": ann.id, "meta": {}}
try:
    Book(title=None, price="x", author=ann).save()
except ValidationError as e:
    assert e.errors == {"title": "is required", "price": "must be a decimal number"}
try:
    Author.create(name="Dup", email="ann@example.com")
except IntegrityError as e:
    print("unique violated:", e)          # UNIQUE constraint failed: authors.email
b.delete()
assert not Book.filter(title="Rust").exists()
```

#### Schema helpers (no migration files)

| Function | Behavior |
|---|---|
| `migrate(models, db=None, dry_run=False) -> list[str]` | Creates missing tables, adds missing columns and adds their indexes. Link tables of `ManyToMany` fields are included. Tables are created in foreign-key order (a cycle raises `ValueError`). It never drops, renames or alters anything. Adding a `NOT NULL` column to an existing table needs a constant default, or it raises `ValueError`. It returns the SQL statements, and runs them unless `dry_run`. They run in one transaction on PostgreSQL, SQLite and SQL Server. `db` defaults to the database the first model is bound to. Calling it with no models and no `db` raises `RuntimeError`. It is safe to run on every start. |
| `diff(models, db=None) -> dict` | Returns `{"missing_tables": [table, ...], "missing_columns": {table: [col, ...]}, "extra_columns": {table: [col, ...]}}`. It reports only and changes nothing. |
| `drop_tables(models, db=None) -> None` | Drops the tables that exist, dependents first. It destroys data and is meant for tests. |
| `create_table_sql(model, dialect, table=None) -> list[str]` | Returns the `CREATE TABLE` and `CREATE INDEX` statements for a model. Pass `db.dialect`. |

```python
from hayabusa.db import diff, drop_tables
class Note(Model):
    text = Text()
db.bind([Note])
assert migrate([Note], dry_run=True) == ['CREATE TABLE "notes" ("id" INTEGER PRIMARY KEY AUTOINCREMENT, "text" TEXT NOT NULL)']
migrate([Note])
assert diff([Note]) == {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}
drop_tables([Note])
assert diff([Note])["missing_tables"] == ["notes"]
```

### Relations

#### `ForeignKey(to, related_name=None, on_delete="CASCADE", **field_options)`

| Argument | Meaning |
|---|---|
| `to` | The target model class, or its class name as a string for forward and self references (`"Author"`, or the model's own name). |
| `related_name` | The name of the reverse accessor on the target. The default is `<model name lowercased>_set`, for example `book_set`. `"+"` creates no reverse accessor. |
| `on_delete` | `"CASCADE"`, `"SET NULL"` (needs `null=True`), `"RESTRICT"` or `"NO ACTION"`. Anything else raises `ValueError`. The database enforces it through the `REFERENCES ... ON DELETE` clause. The ORM itself never cascades. On Oracle, `RESTRICT` emits no clause. |

- The column is always `<name>_id`. It gets an index automatically unless `unique=True`. The column type follows the target's primary key.
- `obj.author` loads the related object on first access through `<Target>.get(pk)`, then caches it. A missing row raises `DoesNotExist`. `obj.author_id` is the raw key and costs no query.
- Assigning `obj.author = x` takes an instance or `None`. A non-instance raises `TypeError`. An unsaved instance raises `ValueError`. Assigning `obj.author_id = 5` also works.
- The reverse accessor `target.<related_name>` is a `QuerySet` filtered to this target. Its `.create(**kw)` fills in the foreign key.
- You can filter with `filter(author=ann)`, `filter(author_id=1)`, `filter(author__id=1)` (no join), or `filter(author__name="Ann")`, which joins. A one-to-one relation is `ForeignKey(..., unique=True)`.

#### `ManyToMany(to, related_name=None, table=None)`

- This is not a `Field`: it takes no `null`, `default` or similar options.
- **Link table:** the default name is `<owner table>_<attribute>`, for example `books_tags`. Pass `table=` to choose another. The table has an `id` column, `<owner class lowercased>_id` and `<target class lowercased>_id`. A self relation uses `from_<x>_id` and `to_<x>_id`. Both foreign keys are `ON DELETE CASCADE`, and the pair is unique. `db.bind()` and `migrate()` include the link table whenever the owner model is in the list.
- **Accessors:** `obj.tags` on the owner, and `tag.<related_name>` on the target (default `<owner lowercased>_set`). Each returns an `M2MQuerySet`: all the `QuerySet` methods, plus the methods below. Assigning to the attribute raises `AttributeError`.

| Method | Behavior |
|---|---|
| `add(*objs_or_pks) -> None` | Inserts the missing links. Existing links are skipped, and so are duplicates within the call. Runs in a transaction. An unsaved instance raises `ValueError`. |
| `remove(*objs_or_pks) -> None` | Deletes those links. |
| `clear() -> None` | Deletes all links of this object. |
| `set(iterable) -> None` | Replaces the links with exactly the given set, in a transaction. |
| `create(**kw) -> instance` | Saves a new target instance and links it, in a transaction. |

- **Filtering through the relation:** `Book.filter(tags__name="go")` and `Tag.filter(books__title="Go")` both work, and so does `Author.filter(books__tags__name="go")`. These joins can return the same row more than once. See [Pitfalls](#pitfalls).

```python
py, web = Tag.create(name="python"), Tag.create(name="web")
go.tags.add(py, web, py)                   # duplicate ignored
assert {t.name for t in go.tags.all()} == {"python", "web"}
go.tags.remove(web)
go.tags.set([web.id])                      # primary keys work too
assert [t.name for t in go.tags] == ["web"]
assert [b.title for b in web.books.all()] == ["Go"]
go.tags.create(name="new")
assert go.tags.count() == 2
go.tags.clear()
assert go.tags.count() == 0
assert [b.title for b in ann.books.order_by("title")] == ["Go", "Zig"]       # reverse foreign key
assert ann.books.create(title="C", price=1).author_id == ann.id
assert go.author.name == "Ann" and go.author_id == ann.id

class Person(Model):
    name = Text()
    boss = ForeignKey("Person", null=True, on_delete="SET NULL", related_name="reports")
    friends = ManyToMany("Person", related_name="friend_of")
db.bind([Person]); migrate([Person])
boss = Person.create(name="B")
emp = Person.create(name="E", boss=boss)
emp.friends.add(boss)
assert boss.reports.get().name == "E" and boss.friend_of.get().name == "E"
boss.delete()
assert emp.refresh().boss_id is None                                          # SET NULL by the database
```

#### Query builder

`db.select`, `db.insert`, `db.update` and `db.delete` build SQL over table and column names, with no model. Each builder method returns a new builder.

| Method | Behavior |
|---|---|
| `db.select(*columns, **aggs)` | Columns are names (see below); none means `*`. Keyword values must be `Count`/`Sum`/`Avg`/`Min`/`Max` (else `TypeError`); the keyword is the column alias. |
| `.from_(table)` | Required before running; otherwise `ValueError`. |
| `.join(table, left, right)`, `.left_join(...)` | `JOIN table ON left = right`. |
| `.where(*q, **lookups)` | The model lookups (`price__lt`, `title__icontains`, `id__in`, `published__isnull`, ...) on names; `Q` objects; dicts for qualified names (`{"b.price__lt": 10}`). `F("b.cost")` refers to a column. Calls AND together. |
| `.group_by(*columns)`, `.having(*q, **lookups)` | `having` lookups use the aggregate names: `having(n__gt=1)`. |
| `.order_by(*keys)` | Names or aggregate names, `-` for descending. Replaces earlier ordering. |
| `.limit(n)`, `.offset(n)`, `.distinct()` | As on `QuerySet`. |
| `.all() -> [dict]`, `iter(select)` | Every row as a dict. Two result columns with the same name raise `ValueError` (alias one). |
| `.first() -> dict or None`, `.value()` | The first row, or its first column. `value()` returns `None` when there is no row. |
| `.count() -> int` | `SELECT COUNT(*) FROM (<select>) sub`. |
| `db.insert(table).values(*dicts, **row)` | One row per dict; keywords add one more row. `.execute()` inserts them in one transaction and returns the summed row count. No rows raise `ValueError`. |
| `.on_conflict(*columns, update=None)` | Upsert on those unique columns, with the same SQL as `Model.upsert`. On a match it sets every other column of the row, or the `update=` names; `update=()` keeps the row. |
| `db.update(table).set(*dicts, **values)` | Values may be `F` expressions. Nothing to set raises `ValueError`. |
| `db.delete(table)` | |
| `.where(...)` on update and delete | As on select, unqualified names. Without `where` every row changes. |
| `.execute() -> int` | Runs an insert, update or delete; returns the driver's row count (MySQL counts an upsert that updated as 2). A builder that is never executed does nothing. On a select it raises `TypeError`. |
| `.sql() -> (str, list)` | The statement and its parameters. An insert of several rows raises `ValueError`; use `.statements()`, a list of `(sql, params)`. |

- Names are `col`, `t.col`, `t.*`, `*`, and with an alias `"books b"`, `"b.title AS t"` or `"b.title t"`. They are quoted (so they are case-sensitive on PostgreSQL and Oracle). Anything else raises `ValueError`; write such SQL with `db.query`. Insert and set columns must be plain names.
- Values are bound and unconverted, as with `db.query`: a model instance stands for its primary key; JSON must be text; SQLite needs `str(decimal)`.
- Results are unconverted driver values (SQLite returns decimals as numbers and dates as text).

```python
from hayabusa.db import Count, F, Q
q = (db.select("a.name", n=Count("*")).from_("books b").join("authors a", "a.id", "b.author_id")
     .group_by("a.name").having(n__gte=1).order_by("-n"))
assert q.first()["name"] == "Ann" and q.count() == 1
assert db.select("title").from_("books").where(Q(title="Go") | Q(title="Zig")).order_by("title").value() == "Go"
assert db.insert("tags").values({"name": "a"}, {"name": "b"}).execute() == 2
db.insert("tags").values(name="a").on_conflict("name", update=()).execute()      # kept, no error
assert db.update("books").set(title=F("title")).where(title="Go").execute() == 1
assert db.delete("tags").where(name__in=["a", "b"]).execute() == 2
```

### Queries

`Model.all()`, `Model.filter(...)` and the other query methods on the model class return a new `QuerySet`. A `QuerySet` is lazy: it runs its SQL when it is iterated, `len()`-ed, `bool()`-ed, indexed, `repr()`-ed, or when you call one of the evaluating methods. After it has run, that same object caches its rows. Chained methods return new, uncached `QuerySet` objects.

#### Methods that return a new QuerySet

| Method | Behavior |
|---|---|
| `all()` | A copy. |
| `using(db)` | Runs this query on another `Database`. |
| `filter(*q, **lookups)` | ANDs `Q` objects and lookups onto the current filter. Lookups on annotation names go into `HAVING`. That works for keyword lookups only, not inside `Q`. |
| `exclude(*q, **lookups)` | Adds `NOT (...)`. `exclude()` with no arguments matches **no rows**. |
| `order_by(*keys)` | **Replaces** any earlier ordering. A key is a field path, a `-` prefix means descending, related paths such as `author__name` work, and so do annotation names. Random ordering (`"?"`) is not supported. Without `order_by`, row order is undefined, except in `first()`. |
| `distinct()` | `SELECT DISTINCT`. |
| `limit(n)`, `offset(n)` | `LIMIT` and `OFFSET`. Each call replaces the earlier value. |
| `qs[a:b]` | Sets offset `a` and limit `b - a`. Steps and negative indexes raise `ValueError`. Slicing an already sliced `QuerySet` gives wrong results (see [Pitfalls](#pitfalls)). |
| `select_related(*paths)` | Loads foreign-key targets in the same query, with `LEFT JOIN`. Paths can chain foreign keys: `"author"`, `"author__publisher"`. Only forward foreign keys are supported. |
| `prefetch_related(*names)` | Runs one extra query per name after the main query. A name can be a forward foreign key, a reverse foreign key (`"books"`) or a many-to-many accessor, on this model only. Nested paths such as `"books__tags"` raise `ValueError`. Prefetched rows serve `obj.books` and `obj.tags` iteration, `len()` and `count()`. Chaining `.filter()` on them queries again. |
| `annotate(**aggs)` | Adds aggregate columns with `GROUP BY` the selected columns: all model columns, or the `values()` paths. Each name becomes an attribute on the instances, or a key in `values()` dicts. A name that clashes with a field raises `ValueError`, and a value that is not an aggregate raises `TypeError`. |
| `values(*paths)` | Rows come back as dicts keyed by path. With no paths, the keys are every attribute (`author_id`, not `author`). Paths may cross relations, for example `"author__name"`. Values go through field conversion. |
| `values_list(*paths, flat=False)` | Rows come back as tuples. With `flat=True` they are single values, and `flat=True` needs exactly one path, or it raises `ValueError`. |

#### Methods that run the query

| Method | Returns / raises |
|---|---|
| `iter(qs)`, `list(qs)`, `len(qs)`, `bool(qs)` | Instances (or dicts and tuples after `values` / `values_list`). |
| `qs[i]` | One row. Raises `IndexError` when there is none. It runs `OFFSET i LIMIT 1` unless the rows are already cached. |
| `count() -> int` | Uses `SELECT COUNT(*)`, or `COUNT(DISTINCT pk)` when a filter joins a to-many relation. When there is a limit, an offset or `distinct()`, it fetches the rows and counts them instead. With annotations it counts the groups. |
| `exists() -> bool` | Runs `SELECT pk ... LIMIT 1`. |
| `first() -> instance or None` | Returns the first row in the current order, or by primary key when there is no `order_by`. |
| `get(*q, **lookups) -> instance` | Fetches up to 2 rows. Raises `Model.DoesNotExist("Book matching query does not exist")` when there are none and `Model.MultipleObjectsReturned` when there are more than one. |
| `aggregate(**aggs) -> dict` | Returns one row of aggregates over the filtered rows. It ignores slicing, ordering, `distinct()` and annotations. A value that is not an aggregate raises `TypeError`. |
| `sql() -> (str, list)` | The `SELECT` statement and parameters this query would run, without running it. |
| `create(**kw) -> instance` | `Model(**kw).save()`. On a reverse foreign-key `QuerySet` it also sets the foreign key. |
| `bulk_create(objs, batch=500) -> list` | Validates every object, then inserts them one `INSERT` per object inside a single transaction, and fills in the primary keys. `batch` is accepted but has no effect. |
| `get_or_create(defaults=None, **lookups) -> (obj, created)` | Use plain field names as `lookups`: they are also passed to `create`. Runs `get(**lookups)`. On `DoesNotExist` it runs `create(**lookups, **defaults)` in a transaction. If another writer inserted the row in the meantime, it catches the `IntegrityError` and calls `get` again. There is no `update_or_create`; see `upsert`. |
| `upsert(on, update=None, **kw) -> instance` | One statement that inserts `Model(**kw)` or, when a row with the same `on` fields (a name or a list of names) exists, updates that row: `INSERT ... ON CONFLICT DO UPDATE` on PostgreSQL and SQLite, `ON DUPLICATE KEY UPDATE` on MySQL, `MERGE` on SQL Server and Oracle. The `on` fields need a unique constraint (PostgreSQL and SQLite raise `DatabaseError` without one; MySQL matches on any unique key). The new row is validated like `save()`, and fields not given take their defaults. On a match it sets the fields given except `on`, plus `auto_now` fields; `update=[names]` picks them instead, and `update=()` changes nothing. It then reads the row back by the `on` values and returns it. Unknown names raise `ValueError`. |
| `update(**values) -> int` | Runs one `UPDATE ... WHERE pk IN (subquery)` and returns the number of rows changed. Values are field names (a foreign key by name, with an instance or a key) and are validated with the field rules: a bad value raises `ValidationError`, and `None` on a non-null field raises `ValidationError`. Unknown names and the primary key raise `ValueError`. `F` expressions are allowed and are not validated. `auto_now` fields are set. Instances already in memory are not changed. `save()` is not called. |
| `delete() -> int` | Runs one `DELETE ... WHERE pk IN (subquery)` and returns the number of rows deleted, which does not include rows the database cascaded. |
| `raw(sql, params=()) -> list` | Runs your own `SELECT` with the **driver's** placeholders: `?` on SQLite and SQL Server, `$1` on PostgreSQL, `%s` on MySQL, `:1` on Oracle. `params` is a sequence. It returns instances of the model. Result columns are matched to model columns by name, ignoring case. An unknown column raises `KeyError`. Select every column of the model, because an attribute that is not selected reads back as the `Field` object. |

There is no `in_bulk`, `bulk_update`, `iterator`, `only`/`defer`, `select_for_update`, `union` or `none`.

#### Lookups

A lookup is `field` or `field__<lookup>`. `__` follows relations: foreign keys, reverse foreign keys and many-to-many. The complete list:

| Lookup | SQL | Notes |
|---|---|---|
| `exact` (default) | `= v` | `None` becomes `IS NULL`. A model instance is replaced by its primary key. |
| `iexact` | `LOWER(col) = LOWER(v)` | |
| `ne` | `<> v` | `None` becomes `IS NOT NULL`. Rows with `NULL` in the column never match. |
| `gt`, `gte`, `lt`, `lte` | `>`, `>=`, `<`, `<=` | |
| `in` | `IN (...)` | Takes any iterable. An empty iterable matches no rows. |
| `range` | `BETWEEN lo AND hi` | Takes a 2-tuple, inclusive at both ends. |
| `isnull` | `IS NULL` / `IS NOT NULL` | Takes `True` or `False`. |
| `contains`, `startswith`, `endswith` | `LIKE '%v%'`, `'v%'`, `'%v'` | `v` must be a `str`, or `ValueError` is raised. `%`, `_` and `!` in `v` are matched literally. Case sensitivity on SQLite and MySQL follows the database: SQLite's `LIKE` ignores ASCII case. |
| `icontains`, `istartswith`, `iendswith` | The same, ignoring case | `ILIKE` on PostgreSQL, `LOWER() LIKE LOWER()` elsewhere. SQLite lowers ASCII letters only. |

On an annotation (`HAVING`), only `exact`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `range` and `isnull` are allowed. An unknown field, or a lookup on a field that is not a relation, raises `ValueError`, for example `"'price' is not a relation (in 'price__foo')"`.

#### `Q`, `F` and expressions

- `Q(**lookups)` ANDs the lookups. `Q(q1, q2)` ANDs the `Q` objects. Combine them with `q1 | q2`, `q1 & q2` and `~q`.
- `F("path")` refers to a column. The path can cross foreign keys in `filter`, but not in `update`.
- Expressions use `+`, `-`, `*` and `/` between `F` objects and plain values, in either order: `F("price") * 2`, `100 - F("stock")`.
- You can use expressions as `update()` values and as the right-hand side of the comparison lookups `exact`, `ne`, `gt`, `gte`, `lt` and `lte`.

```python
from hayabusa.db import F, Q

qs = Book.filter(Q(price__lt=20) | Q(title__icontains="zig"), ~Q(title="C")).order_by("-price", "title")
assert [b.title for b in qs] == ["Zig", "Go"]
assert [b.title for b in Book.filter(author__name__startswith="An", price__gte=F("price"))
        .order_by("title")] == ["C", "Go", "Zig"]
n = Book.filter(author=ann).update(price=F("price") * 2)                  # one UPDATE
assert n == 3 and Book.get(title="Go").price == decimal.Decimal("25.00")
assert Book.filter(title__in=[]).count() == 0
assert Book.filter(published=None).count() == 3                         # IS NULL
assert Book.filter(price__range=(1, 30)).count() == 2
assert list(Book.order_by("title")[1:3].values_list("title", flat=True)) == ["Go", "Zig"]
assert list(Book.values("title", "author__name").order_by("title")[:1]) == [{"title": "C", "author__name": "Ann"}]
assert Book.order_by("price").first().title == "C"
assert Book.filter(title="Go").exists()
print(Book.filter(price__gt=10).sql())           # ('SELECT t0."id", ... WHERE t0."price" > ?', ['10'])
try:
    Book.get(title="nope")
except Book.DoesNotExist:
    pass
assert [b.title for b in Book.raw("SELECT * FROM books WHERE price > ? ORDER BY id", [40])] == ["Zig"]
```

#### Aggregates

`Count(path, distinct=False)`, `Sum`, `Avg`, `Min` and `Max` all take the same arguments. `path` is a field path, which may cross relations: `Count("books")` counts related rows. `"*"` is allowed, as in `Count("*")`.

Result types are the same on every database:

| Aggregate | Result |
|---|---|
| `Count` | `int`, and `0` when there are no rows. |
| `Avg` | `float`, or a `Decimal` rounded to 10 places and normalized for `Decimal` fields. |
| `Sum`, `Min`, `Max` | The field's Python type. |
| any except `Count`, with no rows | `None` |

```python
from hayabusa.db import Avg, Count, Max, Min, Sum

r = Book.aggregate(n=Count("id"), total=Sum("price"), avg=Avg("price"), lo=Min("price"), hi=Max("price"))
assert r == {"n": 3, "total": decimal.Decimal("87.00"), "avg": decimal.Decimal("29"),
             "lo": decimal.Decimal("2.00"), "hi": decimal.Decimal("60.00")}
bob = Author.create(name="Bob", email="bob@example.com")
top = Author.annotate(n=Count("books")).filter(n__gte=1).order_by("-n")
assert [(a.name, a.n) for a in top] == [("Ann", 3)]
assert Author.annotate(n=Count("books")).count() == Author.count()
per_author = Book.values("author__name").annotate(total=Sum("price"))
assert list(per_author) == [{"author__name": "Ann", "total": decimal.Decimal("87.00")}]
```

#### Loading related rows

```python
for b in Book.select_related("author").order_by("id"):
    b.author.name                                    # no extra query
for a in Author.prefetch_related("books").order_by("id"):
    [x.title for x in a.books]                       # one extra query in total, not one per author
for b in Book.prefetch_related("tags", "author"):
    list(b.tags)
```

### Exceptions

All of these are importable from `hayabusa.db`.

| Exception | Base | Raised when |
|---|---|---|
| `DatabaseError` | `Exception` | Any driver error while running a statement through the ORM or through `query`, `query_one`, `query_value` or `execute`, for example a syntax error, a missing table, a lock timeout or a lost connection. The message is the driver's one-line message, and the original exception is suppressed (`from None`). Also raised when no pooled connection is free within `pool_timeout`, during the fail-fast window after a connect failure, and when the migration lock wait runs out. |
| `IntegrityError` | `DatabaseError` | A unique, foreign-key, not-null or check constraint is violated. Detected by the driver's `IntegrityError` class or by keywords in the message. |
| `DoesNotExist` | `Exception` | `get()` finds no row, `refresh()` finds the row gone, or a foreign-key access points to a missing row. Each model has a subclass `Model.DoesNotExist`. This is **not** a `DatabaseError`. |
| `MultipleObjectsReturned` | `Exception` | `get()` finds more than one row (as the per-model subclass), or `query_one` / `query_value` gets more than one row (as the base class). |
| `ValidationError` | `ValueError` | `save()`, `create()`, `bulk_create()` or `update()` gets a bad value or a missing required one. `.errors` is a dict `{field_name: message}`. `str(e)` is `"f1: msg; f2: msg"`. |
| `PreconditionFailed` | `Exception` | A migration's precondition is false and its `on_fail` is `"halt"`. |

The ORM also raises standard exceptions:

- `ValueError`: a bad lookup, field path or slice; a raw-SQL parameter mismatch; `migrate()` adding a `NOT NULL` column with no default; a bad `on_delete`; linking or deleting an unsaved object; a bad migration name or `to`.
- `TypeError`: unknown keyword arguments to `Model()`; a non-aggregate passed to `annotate` or `aggregate`; assigning the wrong type to a foreign key; a `ForeignKey` used as the primary key.
- `RuntimeError`: the model is not bound to a database.
- `KeyError`: an unknown URL scheme, or a `raw()` column that is not in the model.
- `AttributeError`: a query method called on an instance (`book.filter(...)`), or assigning to a many-to-many attribute.
- **The driver's own exceptions** (not translated): the first failed connect attempt, and errors in `execute_raw`. That includes `BEGIN`, `COMMIT` and `ROLLBACK` inside `transaction()`.

```python
from hayabusa.db import DatabaseError
try:
    db.query("SELECT * FROM no_such_table")
except DatabaseError as e:
    assert not isinstance(e, IntegrityError) and "no such table" in str(e)
try:
    Book.create(title="X", author_id=999999)               # foreign keys are on in SQLite
except IntegrityError:
    pass
```

### Migrations

There are two ways to manage the schema:

1. `migrate(models)` creates missing tables and columns, and that is all it does. See [Schema helpers](#schema-helpers-no-migration-files).
2. **Migration files** cover renames, drops, type changes and data changes. Applied migrations are recorded by name in the table `orm_migrations`, with columns `name` (primary key, at most 200 characters), `applied` (a datetime) and `ran` (a bool; false means `mark_ran` recorded it without running it). Each migration runs once per database.

#### CLI

The CLI runs as `hayabusa ...`, or as `python -m hayabusa ...`. Run it in the project folder. It needs a `models.py` that defines `db = Database(url)` and calls `db.bind([...])`. The models are `db.models`, and files go in `./migrations/`.

| Command | Behavior |
|---|---|
| `hayabusa makemigrations [name]` | Writes `migrations/NNNN_<name>.py` from the difference between `db.models` and the schema the existing files build. The name defaults to `initial`, or `auto` when files already exist. It needs no database. It prints `no changes: models.py matches migrations/` when there is nothing to do. |
| `hayabusa makemigrations --empty [name]` | Writes a file with empty `up` and `down` lists. The name defaults to `data`. |
| `hayabusa migrate` / `hayabusa migrate up [rev]` | Applies every pending file in file-name order, stopping after `rev` when given. `rev` is a full name or a unique prefix such as `0003`. It prints `applied <name>`, or `nothing to do`. |
| `hayabusa migrate down [rev]` | Without `rev`, reverts the last applied file. With `rev`, reverts every file after `rev`, and `rev` stays applied. `base` reverts all files. It prints `reverted <name>`. |
| `... --sql` | Added to `migrate`, `migrate up` or `migrate down`: prints `-- <name>` and the SQL for each migration, and runs nothing. Preconditions are not checked. |
| `hayabusa migrate check` | Exits with status 1 and prints the reason if any of these is true: the models have changes that no file holds, a file is not applied, or every file is applied but `diff()` still finds missing tables, missing columns or extra columns. Otherwise it prints `up to date` and exits with status 0. |

Errors (`ValueError`, `DatabaseError`, `PreconditionFailed`) exit with status 1 and the message `hayabusa <command>: <message>`.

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
| `RunSQL(sql, **params)` | Runs the SQL through `db.execute(sql, **params)`, so `:name` parameters work. `sql` is a string, a list of strings, or a dict keyed by dialect name with `"*"` as the fallback. When neither key matches, it raises `ValueError`. |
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
- **SQLite and foreign keys:** foreign-key enforcement is turned off while a migration runs, so that table rebuilds do not cascade. `PRAGMA foreign_key_check` runs at the end. A violation raises `IntegrityError` and rolls the migration back.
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
    Migration("0004_py", RunPython(lambda db: db.execute("UPDATE scratch SET qty = qty + 1"))),
]
assert upgrade(code, db2, to="0003") == ["0001_scratch", "0002_seed", "0003_rename"]
assert upgrade(code, db2) == ["0004_py"]
assert db2.query_value("SELECT qty FROM scratch") == 2
try:
    downgrade(code, db2)                       # 0004 has no down
except ValueError as e:
    print(e)                                       # migration 0004_py has no down operations: it cannot be reverted
assert downgrade(code[:3], db2, to="0001") == ["0003_rename", "0002_seed"]
```

### Pitfalls

- **Database calls in inline handlers block the worker.** Inline handlers run on the worker's event loop. Mark every handler that touches the ORM with `@threaded`, or create the app with `Hayabusa(threaded=True)`. Otherwise one slow query stalls every connection on that worker, and the watchdog (`worker_timeout`, default 30 s) can kill the worker.
- **SQLite with several worker processes:** every worker writes to the same file, and SQLite allows one writer at a time. WAL mode is the default and lets readers proceed while a write runs. Other writers wait up to `timeout` seconds (default 5) and then fail with `DatabaseError: database is locked`. A deferred `BEGIN` transaction that reads and then writes can fail at once with `database is locked` when another connection has written in between. The busy timeout does not help in that case. Keep transactions short, put writes first, or use PostgreSQL or MySQL for write-heavy apps.
- **`sqlite://` and `sqlite:///:memory:`** give each thread its own separate, empty database. Tables created in one thread do not exist in another (`DatabaseError: no such table`). The same applies to each worker process. Use a file.
- **SQLite needs version 3.35 or newer:** inserts use `INSERT ... RETURNING`.
- **Do not open connections before forking yourself:** forked children drop the inherited connection, but each `Database()` registers an at-fork hook for as long as the process lives. Create `Database` objects once, at import time.
- **Connection count:** the default of one connection per thread can exceed the database's `max_connections` (servers × workers × 65). Set `?max_connections=N` or use a pooler.
- **A dropped connection is not retried.** The statement that hit it raises `DatabaseError`, and the next query reconnects. Retry idempotent work yourself.
- **The first connect error is not a `hayabusa.db` exception.** Catch `Exception`, or the driver's error, as well as `DatabaseError`, around code that may make the first connection.
- **`ne` and `exclude` drop NULL rows:** `filter(x__ne=3)` and `exclude(x=3)` do not return rows where `x IS NULL`. Add `| Q(x=None)` to include them.
- **`exclude()` with no arguments matches nothing.**
- **Joins through to-many relations repeat rows:** `Author.filter(books__price__gt=1)` returns an author once per matching book. Add `.distinct()`. `count()` already counts each row once. Annotating two to-many aggregates in one query, such as `Count("books")` and `Count("tags")`, multiplies the counts.
- **Slicing a sliced QuerySet gives wrong rows:** `qs[:5][2:]` returns up to 5 rows from offset 2, not 3 rows. `qs[:5][7:9]` produces a negative `LIMIT`, which SQLite treats as no limit. Slice once, from the unsliced QuerySet.
- **`aggregate()` ignores slices:** `qs.order_by("-price")[:3].aggregate(s=Sum("price"))` sums every filtered row. Sum in Python, or use a subquery in raw SQL.
- **`update()` and `delete()` on an ordered slice hit arbitrary rows:** the ordering is dropped from the `pk IN (subquery LIMIT n)`. For example, `Book.order_by("-price")[:3].delete()` deletes 3 unspecified rows. Fetch the primary keys first: `ids = list(qs.values_list("id", flat=True)); Book.filter(id__in=ids).delete()`.
- **`save()` on a row that was deleted elsewhere** runs an `UPDATE` that matches nothing. It raises nothing and inserts nothing.
- **`save()` validates every field**, even with `update_fields`. A row loaded from the database with a value that fails validation (for example a `Text` longer than `max_length`) cannot be saved until you fix that value.
- **`auto_now_add` overwrites explicit values** on the first save. To keep your own value, use `default=` instead.
- **Mutable defaults are shared:** use `default=list` or `default=dict`, never `[]` or `{}`.
- **`DateTime()` is timezone-aware by default:** naive datetimes raise `ValidationError("must be timezone-aware (field has tz=True)")`. Use `datetime.now(timezone.utc)`, or declare `tz=False`.
- **`Date` rejects `datetime` objects:** pass `.date()`.
- **`Bool` and `Int` are strict:** `Bool` needs a real `bool`, and `Int` rejects `bool` and `str`. Convert request data such as `"1"` and `"on"` before you assign it.
- **Raw SQL bypasses field conversion:** pass `str(Decimal)` and ISO strings to SQLite. Expect text back for dates, datetimes, UUIDs and JSON. Use `QuerySet.raw()` to get converted instances.
- **`QuerySet.raw()` uses the driver's placeholders, but `db.query()` uses `:name`.** Do not mix them up.
- **`ForeignKey(column=...)` is ignored:** the column is always `<name>_id`.
- **Model subclasses do not inherit fields.** Repeat the fields, or build the classes with a helper function.
- **`bulk_create` sends one `INSERT` per row**, inside one transaction. `batch` does nothing.
- **Mass assignment:** never write `Model.create(**request_json)`. Pick the fields a client may set.
- **`to_dict()` and `c.json(obj)` send every column**, including secrets such as password hashes. Build the dict yourself for public output.
- **`order_by()` replaces the ordering, and without it row order is undefined.** Pagination with slices needs an explicit `order_by`.
- **Migrations on MySQL and Oracle are not atomic.** Back up the database before running migrations that drop or alter anything. Run them from one place (a release step) on SQLite and Oracle, which have no migration lock.
- **`migrate()` never changes existing columns.** A changed type, `null` or `unique` needs an `AlterColumn` migration. A new `NOT NULL` column needs a constant `default`.
