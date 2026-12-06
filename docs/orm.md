# ORM

`hayabusa.orm` maps classes to tables. It works with PostgreSQL, SQLite, MySQL/MariaDB, SQL Server and Oracle.

```python
from hayabusa import orm

db = orm.connect("sqlite:///app.db")
```

| Database | URL | Extra package |
|---|---|---|
| SQLite | `sqlite:///app.db` (relative), `sqlite:////var/data/app.db` (absolute) | none |
| PostgreSQL | `postgresql://user:password@host:5432/dbname?sslmode=verify-full` | `psycopg[binary]` (3.2 or newer) |
| MySQL, MariaDB | `mysql://user:password@host/dbname` | `pymysql` |
| SQL Server | `mssql://user:password@host/dbname` | `pyodbc` |
| Oracle | `oracle://user:password@host/service` | `oracledb` |

Every value is sent as a bound parameter, and table and column names come only from your model definitions, so queries built through the ORM are not open to SQL injection.

## Models

```python
class Author(orm.Model):
    name = orm.Text(max_length=100)
    email = orm.Text(max_length=200, unique=True)
    joined = orm.DateTime(auto_now_add=True)


class Tag(orm.Model):
    name = orm.Text(max_length=30, unique=True)


class Book(orm.Model):
    title = orm.Text(max_length=200, index=True)
    price = orm.Decimal(10, 2, default=0)
    published = orm.Date(null=True)
    author = orm.ForeignKey(Author, related_name="books", on_delete="CASCADE")
    tags = orm.ManyToMany(Tag, related_name="books")
    meta = orm.JSON(default=dict)
```

Each model gets an auto-incrementing `id` primary key. The table name is the class name in snake case, plural (`Book` → `books`); set `__table__ = "name"` in the class to choose another.

| Field | Python type | Notes |
|---|---|---|
| `Int()`, `BigInt()` | `int` | |
| `Float()` | `float` | |
| `Decimal(max_digits, places)` | `decimal.Decimal` | exact; use it for money |
| `Text(max_length=None)` | `str` | `max_length` is validated on save |
| `Bool()` | `bool` | |
| `DateTime(auto_now_add=False, auto_now=False)` | `datetime` | time-zone aware, stored in UTC |
| `Date()`, `Time()` | `date`, `time` | |
| `JSON()` | dict, list, ... | |
| `Bytes()` | `bytes` | |
| `UUID()` | `uuid.UUID` | |
| `ForeignKey(Model, related_name=, on_delete=)` | the related object | `on_delete`: `"CASCADE"`, `"SET NULL"` or `"RESTRICT"` |
| `ManyToMany(Model, related_name=)` | a query set | uses a link table |

Options every field takes: `null=False`, `default=` (a value or a function), `unique=False`, `index=False`, `primary_key=False`, `column="name"`.

## Creating tables

```python
orm.migrate([Author, Tag, Book])
```

`migrate` creates missing tables and adds missing columns and indexes. It never drops or changes anything, so it is safe to run on every start. For renames, drops and type changes see [Migrations](#migrations).

## Create, read, update, delete

```python
ann = Author.objects.create(name="Ann", email="ann@example.com")

book = Book(title="Fast Python", price="29.90", author=ann)
book.save()                                   # INSERT; later saves UPDATE

book = Book.objects.get(id=1)                 # exactly one row, or an exception
book.price += 5
book.save()
book.delete()

author, created = Author.objects.get_or_create(email="bob@example.com", defaults={"name": "Bob"})
Book.objects.bulk_create([Book(title=t, author=ann) for t in titles])
```

`get()` raises `orm.DoesNotExist` when no row matches and `orm.MultipleObjectsReturned` when several do. Each model also has its own subclass, so `except Book.DoesNotExist` works.

Saving validates first. A bad value raises `orm.ValidationError`, whose `errors` is a dict of field name to message. A broken unique, foreign-key or not-null rule raises `orm.IntegrityError`.

```python
@app.onError
def on_error(err, c):
    if isinstance(err, orm.ValidationError):
        return c.json({"errors": err.errors}, 422)
    if isinstance(err, orm.DoesNotExist):
        return c.json({"error": "not found"}, 404)
    if isinstance(err, orm.IntegrityError):
        return c.json({"error": "conflicts with existing data"}, 409)
    raise err
```

`obj.to_dict()` returns the fields as a dict, and `c.json(obj)` uses it, so model instances can be returned as JSON directly. Send only the fields a client may see.

Never pass a request body straight into a model (`Book.objects.create(**c.req.json())`): the client could set any column. Pick the fields you accept.

## Queries

A query set is lazy. Nothing reaches the database until you loop over it, slice it, or call a method that needs a result.

```python
qs = Book.objects.filter(price__lt=20).exclude(published=None).order_by("-published", "title")
for book in qs[:10]:
    ...
```

| Lookup | SQL meaning |
|---|---|
| `field=value`, `field__exact` | equals |
| `field__ne` | not equal |
| `field__gt`, `__gte`, `__lt`, `__lte` | comparisons |
| `field__in=[...]` | one of |
| `field__range=(low, high)` | between, inclusive |
| `field__isnull=True` | is null |
| `field__contains`, `__startswith`, `__endswith` | substring match |
| `field__iexact`, `__icontains`, `__istartswith`, `__iendswith` | the same, ignoring case |

Follow relations with a double underscore: `Book.objects.filter(author__name="Ann")`, `Author.objects.filter(books__tags__name="python")`.

Combine conditions with `Q` objects, and refer to columns with `F`:

```python
from hayabusa.orm import Q, F

Book.objects.filter(Q(price__lt=10) | Q(title__icontains="free"), ~Q(author=ann))
Book.objects.filter(author=ann).update(price=F("price") * 2)     # one UPDATE statement, returns the row count
Book.objects.filter(published__lt=cutoff).delete()               # returns the row count
```

Methods that return a query set: `filter`, `exclude`, `order_by`, `distinct`, `limit`, `offset`, slicing, `select_related`, `prefetch_related`, `annotate`, `values`, `values_list`, `using(db)`.

Methods that run the query: iteration, `get`, `first`, `count`, `exists`, `aggregate`, `update`, `delete`, `raw`.

```python
Book.objects.filter(author=ann).count()
Book.objects.filter(title="X").exists()
Book.objects.order_by("price").first()                           # None if there is no row
Book.objects.values("title", "author__name")                     # dicts
Book.objects.values_list("title", flat=True)                     # plain values
Book.objects.raw("SELECT * FROM books WHERE price > ?", [10])    # your own SQL, model instances back
                                                                 # (placeholders are the database's own: ? on SQLite, $1 on PostgreSQL)
Book.objects.filter(price__gt=10).sql()                          # (sql, params), for debugging
```

### Aggregates

```python
from hayabusa.orm import Avg, Count, Max, Min, Sum

Book.objects.aggregate(n=Count("id"), average=Avg("price"), top=Max("price"))
Author.objects.annotate(n=Count("books")).order_by("-n")         # each author gets .n
```

## Relations

```python
book.author              # the Author; loaded on first access, then cached
book.author_id           # the raw key, no query
ann.books                # a query set: ann.books.filter(price__lt=10)

book.tags.add(python, web)
book.tags.remove(web)
book.tags.set([python])
book.tags.clear()
python.books.all()
```

Loading a relation inside a loop runs one query per row. Load it up front instead:

```python
Book.objects.select_related("author")          # one query with a JOIN; for foreign keys
Author.objects.prefetch_related("books")       # one extra query for all authors; for reverse and many-to-many
```

## Transactions

```python
with db.transaction():
    order = Order.objects.create(user=user, total=total)
    Product.objects.filter(id=pid, stock__gte=1).update(stock=F("stock") - 1)
```

The block commits when it ends and rolls back if an exception leaves it. Blocks nest, using savepoints. Outside a block, each statement commits on its own.

## Connections

- Each thread has its own connection, opened on first use. `@threaded` handlers need no locking around queries.
- Each worker process has its own connections. A connection opened before the workers start (by `orm.migrate()` in `__main__`, for instance) stays with the master and is never shared.
- A connection that breaks is replaced on the next query. Queries are never retried automatically, because repeating a write is not always safe.
- After a failed connection attempt, further attempts fail at once for two seconds with `orm.DatabaseError` instead of each request waiting for the timeout. This keeps the site responsive while the database is down.
- PostgreSQL URLs accept `connect_timeout` (default 5 seconds, at least 2), `query_timeout` (default 10 seconds) and `sslmode` (`disable`, `require`, `verify-full`) as query parameters. Use `sslmode=verify-full` across any network you do not control; it checks the server's certificate against the system's certificate authorities unless `sslrootcert` names a file. `query_timeout` makes the server cancel a statement that runs longer, and TCP keepalives drop a connection whose server no longer answers.
- With SQLite, use a file. `sqlite:///:memory:` gives every thread its own separate empty database.

To use more than one database, keep the object `orm.connect()` or `orm.Database(url)` returns and pass it on: `Book.objects.using(replica).filter(...)`, `book.save(db=archive)`.

## Migrations

`orm.migrate()` covers adding tables and columns, and is enough while a project is young. For everything else there are migration files: one file per change, each with an `up` list and a `down` list, applied in order of file name and recorded in the `orm_migrations` table.

### Migration files

`hayabusa makemigrations` compares the models with the schema that the files in `migrations/` already build, and writes the next file. It needs no database.

```
hayabusa makemigrations add_slug     # writes migrations/0002_add_slug.py
hayabusa makemigrations --empty fix  # writes an empty migrations/0003_fix.py, for changes you write yourself
hayabusa migrate                     # applies every file not yet applied
hayabusa migrate down                # reverts the last applied file
hayabusa migrate down 0001           # reverts back to 0001 (0001 stays applied); "base" reverts all
hayabusa migrate up 0003             # applies up to and including 0003
hayabusa migrate --sql               # prints the statements, runs nothing
hayabusa migrate check               # exit 1 if models, files and database disagree: for CI
```

The commands expect the layout `hayabusa new` creates: `models.py` with a `MODELS` list, and the database in `DATABASE_URL`. A generated file looks like this:

```python
"""add_slug"""
from hayabusa import orm

t_books = orm.table('books', {
    'id': orm.AutoField(),
    'title': orm.Text(max_length=200, index=True),
    'slug': orm.Text(max_length=200, null=True),
})

up = [
    orm.CreateTables(t_books),          # adds the missing column
]

down = [
    orm.DropColumn('books', 'slug'),
]
```

`orm.table()` freezes a table definition into the file, so the file keeps its meaning after the model changes again. Read every generated file before you apply it, and edit `up` and `down` freely until it has run somewhere. After that, add a new file instead.

What the generator detects: new and dropped tables, new and dropped columns, changed type, length and nullability, `index=True` added or removed, and changed seed rows. What it cannot know:

- A rename looks like a drop and an add, which loses the data. Replace the pair with `orm.RenameColumn('books', 'name', 'title')` in `up` and the reverse in `down`.
- A changed `unique` is applied only on SQLite, and a changed `__unique_together__` is not detected. Add or drop those with `AddIndex(..., unique=True)`, `DropIndex` or `RunSQL`.
- Changes made with `RunSQL` are invisible to it.
- A new `NOT NULL` column on an existing table needs a constant default; the generator refuses without one.

Reverting a dropped column or table brings back the structure, not the data.

From Python, the same functions are `orm.make_migration(MODELS, name)`, `orm.upgrade("migrations")` and `orm.downgrade("migrations")`. Once a project has migration files, call `orm.upgrade("migrations")` where it called `orm.migrate(MODELS)`, or run `hayabusa migrate` as a release step.

### Seed data

A table whose rows are constants (statuses, kinds, roles) lists them on the model. Every row names its primary key:

```python
class Status(orm.Model):
    code = orm.Text(max_length=20, primary_key=True)
    name = orm.Text(max_length=50)
    __seed__ = [
        {"code": "open", "name": "Open"},
        {"code": "closed", "name": "Closed"},
    ]
```

`makemigrations` turns added and changed rows into `orm.Seed(table, rows)`, which inserts a missing row and updates an existing one, so it is safe to run twice. A row removed from `__seed__` becomes `orm.Seed(table, delete=[key])`. Give seeded tables a primary key you assign (a code, or `orm.Int(primary_key=True)`): PostgreSQL and SQL Server do not accept or track explicit values in an auto-increment column the way SQLite and MySQL do.

### Retiring a record

A record that other rows point at is retired with an ordinary data migration: move the references, then delete the record.

For a seeded row, remove it from `__seed__` and run `hayabusa makemigrations retire_legacy`. The file deletes the row and names the foreign keys that may still point at it:

```python
up = [
    # tickets.status_id may still point at them: move it first, e.g. orm.RunSQL("UPDATE tickets SET status_id = ... WHERE status_id = 'legacy'"),
    orm.Seed(t_statuses, delete=['legacy']),
]

down = [
    orm.Seed(t_statuses_old, [
        {'code': 'legacy', 'name': 'Legacy'},
    ]),
]
```

Write the `UPDATE` above the delete:

```python
up = [
    orm.RunSQL("UPDATE tickets SET status_id = 'closed' WHERE status_id = 'legacy'"),
    orm.Seed(t_statuses, delete=['legacy']),
]
```

`down` puts the row back, but the tickets stay on `closed`: nothing records which ones moved. For a record that is not seeded, start from `hayabusa makemigrations --empty retire_legacy` and write both statements with `orm.RunSQL`.

If you skip the `UPDATE`, the database's foreign keys decide: `RESTRICT` and `NO ACTION` refuse the delete and the migration rolls back. With `CASCADE`, PostgreSQL, MySQL, SQL Server and Oracle delete the referencing rows. SQLite refuses, because migrations there run with foreign keys checked at the end.

For other one-off changes to data, `orm.RunPython(fn)` calls `fn(db)` inside the migration, and `orm.RunSQL(sql)` runs a statement.

### Preconditions

A migration file can check the database before it runs, as Liquibase preconditions do:

```python
from hayabusa import orm

pre = [
    orm.SQLCheck("SELECT COUNT(*) FROM statuses WHERE code = 'closed'", 1),
]
on_fail = "halt"

up = [
    orm.RunSQL("UPDATE tickets SET status_id = 'closed' WHERE status_id = 'legacy'"),
    orm.RunSQL("DELETE FROM statuses WHERE code = 'legacy'"),
]
down = None
```

Every precondition must be true, or `on_fail` decides:

| `on_fail` | Effect |
|---|---|
| `"halt"` (default) | raise `orm.PreconditionFailed`; this and later migrations do not run |
| `"skip"` | leave this migration pending and go on; it is checked again next time |
| `"mark_ran"` | record it as applied without running it (for a change the database already has) |

| Precondition | True when |
|---|---|
| `TableExists(table)` | the table exists |
| `ColumnExists(table, column)` | the column exists |
| `SQLCheck(sql, expect)` | the first value the query returns equals `expect` |
| `Not(precondition)` | the precondition is false |

Any function `fn(db)` that returns true or false also works. Preconditions are checked only when a migration is about to run, not by `--sql`. Downgrading a migration that was marked as applied only removes its record. `makemigrations` assumes every file's `up` ran, including skipped ones.

### Migrations in code

Migrations can also be a list in code. `down=`, `pre=` and `on_fail=` are optional; a migration without `down` cannot be reverted:

```python
MIGRATIONS = [
    orm.Migration("0001_rename_title", orm.RenameColumn(Book, "name", "title"),
                  down=[orm.RenameColumn(Book, "title", "name")],
                  pre=[orm.ColumnExists(Book, "name")], on_fail="mark_ran"),
    orm.Migration("0002_price_to_decimal", orm.AlterColumn(Book, "price")),
    orm.Migration("0003_backfill_slugs", orm.RunSQL("UPDATE books SET slug = lower(title) WHERE slug IS NULL")),
    orm.Migration("0004_drop_legacy", orm.DropColumn(Book, "legacy_code")),
]

orm.migrate(MODELS)
orm.upgrade(MIGRATIONS)          # orm.apply_migrations is the same function
```

Applied names are recorded in the `orm_migrations` table, so each migration runs once per database. Never edit or reorder a migration that has run somewhere; add a new one.

### Operations

| Operation | Effect |
|---|---|
| `CreateTables(*models)` | create missing tables and add missing columns, as `migrate()` does |
| `RenameColumn(Model, old, new)` | rename, keeping the data |
| `AlterColumn(Model, field)` | change a column's type and nullability to match the model |
| `AddIndex(Model, *fields, unique=False)` | add an index |
| `DropIndex(Model, *columns, unique=False)` | drop an index made by `AddIndex` or `index=True` |
| `RenameTable(old, new)` | rename a table |
| `Seed(Model, rows, delete=[])` | insert or update constant rows by primary key; delete rows by primary key |
| `RunSQL(sql)` | your own statement; pass a dict keyed by database name for per-database SQL |
| `RunPython(fn)` | call `fn(db)` |
| `RebuildTable(Model)` | recreate the table from the model and copy the data |
| `DropColumn(Model, column)` | **destroys the column's data** |
| `DropTable(Model)` | **destroys the table and its data** |

Each operation takes a model, a table frozen with `orm.table()`, or, where only the name matters, a table name.

On PostgreSQL, SQLite and SQL Server each migration runs in one transaction, up or down: it applies fully or not at all. MySQL and Oracle commit schema changes immediately, so a failure there can leave a migration half applied.

Before you run migrations:

- `hayabusa migrate --sql`, or `dry_run=True` on `orm.upgrade()` and `orm.downgrade()`, returns the SQL without running it.
- `hayabusa migrate check` reports model changes without a file, files not applied, and columns that differ between the models and the database (`orm.diff(MODELS)`).
- Back up the database before a migration that drops or alters anything.

When several servers start at once, run migrations from one place (a release step, or one designated server), not from every server.

## Raw SQL

For a query the ORM should not build, run SQL on the database object. Placeholders are the database's own (`$1` on PostgreSQL, `?` on SQLite), and values are still sent as bound parameters:

```python
db = orm.connect(os.environ["DATABASE_URL"])
result = db.execute("SELECT id, name FROM users WHERE id = $1", (7,))
result.columns, result.rows, result.rowcount      # ["id", "name"], [[7, "Ann"]], 1
```
