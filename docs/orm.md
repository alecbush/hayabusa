# ORM

`hayabusa.orm` has two parts. A `Model` maps a class to a table and carries the usual ORM functions: `Book.create(...)`, `Book.filter(...)`, `book.save()`. A `Database` is the connection and a query builder over table names: `db.select(...).from_("books")`. It works with PostgreSQL, SQLite, MySQL/MariaDB, SQL Server and Oracle.

```python
from hayabusa import orm

db = orm.Database("sqlite:///app.db")

class Author(orm.Model):
    name = orm.Text(max_length=100)

db.bind([Author])        # Author now reads and writes through db
```

`db.bind(models)` makes each model, and the link tables of its many-to-many fields, use that database. A model uses one database at a time; bind once at startup, after the models are defined. `db.models` lists what is bound. A model that is not bound raises `RuntimeError` on its first query.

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
orm.migrate(db.models)
```

`migrate` uses the database the models are bound to (or `db=` when given). It creates missing tables and adds missing columns and indexes. It never drops or changes anything, so it is safe to run on every start. For renames, drops and type changes see [Migrations](#migrations).

## Create, read, update, delete

```python
ann = Author.create(name="Ann", email="ann@example.com")

book = Book(title="Fast Python", price="29.90", author=ann)
book.save()                                   # INSERT; later saves UPDATE

book = Book.get(id=1)                         # exactly one row, or an exception
book.price += 5
book.save()
book.delete()

author, created = Author.get_or_create(email="bob@example.com", defaults={"name": "Bob"})
author = Author.upsert(on="email", email="bob@example.com", name="Robert")   # insert, or update the match
Book.bulk_create([Book(title=t, author=ann) for t in titles])
```

`upsert` is one statement: it inserts the row, or, when a row with the same `on` fields exists, updates that row. The `on` fields need a unique constraint. On a match it changes the fields you passed except `on` (and `auto_now` fields); `update=["name"]` names them instead, and `update=()` leaves the row as it is. It returns the row as it is afterwards.

Query methods are called on the class, never on an instance: `ann.filter(...)` raises `AttributeError`, because it would read as a query about that one row. A field named like a query method (`count`, say) hides that method on its model; use `Book.all().count()` there. Bulk `update` and `delete` run on a query set: `Book.filter(...).update(...)`, `Book.all().delete()`.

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

Never pass a request body straight into a model (`Book.create(**c.req.json())`): the client could set any column. Pick the fields you accept.

## Queries

A query set is lazy. Nothing reaches the database until you loop over it, slice it, or call a method that needs a result.

```python
qs = Book.filter(price__lt=20).exclude(published=None).order_by("-published", "title")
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

Follow relations with a double underscore: `Book.filter(author__name="Ann")`, `Author.filter(books__tags__name="python")`.

Combine conditions with `Q` objects, and refer to columns with `F`:

```python
from hayabusa.orm import Q, F

Book.filter(Q(price__lt=10) | Q(title__icontains="free"), ~Q(author=ann))
Book.filter(author=ann).update(price=F("price") * 2)             # one UPDATE statement, returns the row count
Book.filter(published__lt=cutoff).delete()                       # returns the row count
```

Methods that return a query set: `filter`, `exclude`, `order_by`, `distinct`, `limit`, `offset`, slicing, `select_related`, `prefetch_related`, `annotate`, `values`, `values_list`, `using(db)`.

Methods that run the query: iteration, `get`, `first`, `count`, `exists`, `aggregate`, `update`, `delete`, `raw`. Every one of them except `update` and `delete` is also on the model class: `Book.filter(...)`, `Book.count()`.

```python
Book.filter(author=ann).count()
Book.filter(title="X").exists()
Book.order_by("price").first()                                   # None if there is no row
Book.values("title", "author__name")                             # dicts
Book.values_list("title", flat=True)                             # plain values
Book.raw("SELECT * FROM books WHERE price > ?", [10])            # your own SQL, model instances back
                                                                 # (placeholders are the database's own: ? on SQLite, $1 on PostgreSQL)
Book.filter(price__gt=10).sql()                                  # (sql, params), for debugging
```

### Aggregates

```python
from hayabusa.orm import Avg, Count, Max, Min, Sum

Book.aggregate(n=Count("id"), average=Avg("price"), top=Max("price"))
Author.annotate(n=Count("books")).order_by("-n")                 # each author gets .n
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
Book.select_related("author")                  # one query with a JOIN; for foreign keys
Author.prefetch_related("books")               # one extra query for all authors; for reverse and many-to-many
```

## Transactions

```python
with db.transaction():
    order = Order.create(user=user, total=total)
    Product.filter(id=pid, stock__gte=1).update(stock=F("stock") - 1)
```

The block commits when it ends and rolls back if an exception leaves it. Blocks nest, using savepoints. Outside a block, each statement commits on its own.

## Connections

- Each thread has its own connection, opened on first use. `@threaded` handlers need no locking around queries.
- Each worker process has its own connections. A connection opened before the workers start (by `orm.migrate()` in `__main__`, for instance) stays with the master and is never shared.
- A connection that breaks is replaced on the next query. Queries are never retried automatically, because repeating a write is not always safe.
- After a failed connection attempt, further attempts fail at once for two seconds with `orm.DatabaseError` instead of each request waiting for the timeout. This keeps the site responsive while the database is down.
- PostgreSQL URLs accept `connect_timeout` (default 5 seconds, at least 2), `query_timeout` (default 10 seconds) and `sslmode` (`disable`, `require`, `verify-full`) as query parameters. Use `sslmode=verify-full` across any network you do not control; it checks the server's certificate against the system's certificate authorities unless `sslrootcert` names a file. `query_timeout` makes the server cancel a statement that runs longer, and TCP keepalives drop a connection whose server no longer answers.
- By default a process opens one connection per thread that queries: up to `threads + 1` per worker (65 with the default `threads=64`). Add `max_connections=N` to the URL to cap what one worker process opens: `postgresql://app@db/app?max_connections=10`. A thread keeps its connection while a statement or a `db.transaction()` block runs; in between, another thread may take it over, so connections are shared without being reopened. When all N are in use, a query waits up to `pool_timeout` seconds (default 5) and then raises `orm.DatabaseError`. The database must allow `servers x workers x N` connections in total.
- With SQLite, use a file. `sqlite:///:memory:` gives every thread its own separate empty database.

To use more than one database, bind each group of models to its own `orm.Database`. For a single query on another database, pass it: `Book.using(replica).filter(...)`, `book.save(db=archive)`.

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

The commands expect the layout `hayabusa new` creates: `models.py` defines `db = orm.Database(url)` and binds the models with `db.bind([...])`. A generated file looks like this:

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

What the generator detects: new and dropped tables, new and dropped columns, changed type, length and nullability, and `index=True` added or removed. What it cannot know:

- A rename looks like a drop and an add, which loses the data. Replace the pair with `orm.RenameColumn('books', 'name', 'title')` in `up` and the reverse in `down`.
- A changed `unique` is applied only on SQLite, and a changed `__unique_together__` is not detected. Add or drop those with `AddIndex(..., unique=True)`, `DropIndex` or `RunSQL`.
- Changes made with `RunSQL` are invisible to it.
- A new `NOT NULL` column on an existing table needs a constant default; the generator refuses without one.

Reverting a dropped column or table brings back the structure, not the data.

From Python, the same functions are `orm.make_migration(db.models, name)`, `orm.upgrade("migrations", db)` and `orm.downgrade("migrations", db)`. Once a project has migration files, call `orm.upgrade("migrations", db)` where it called `orm.migrate(db.models)`, or run `hayabusa migrate` as a release step.

Only one `upgrade` or `downgrade` runs at a time per database. On PostgreSQL, MySQL and SQL Server a database lock makes servers that migrate on start take turns: the first applies the files, the others wait (up to `orm.MIGRATION_LOCK_WAIT`, 600 seconds) and then find nothing to do. SQLite and Oracle have no such lock: run migrations from one place there.

### Data migrations

Changes to data go in a file of their own, as SQL or as Python. `hayabusa makemigrations --empty statuses` writes an empty one to fill in:

```python
"""statuses"""
from hayabusa import orm

up = [
    orm.RunSQL("INSERT INTO statuses (code, name) VALUES ('open', 'Open'), ('closed', 'Closed'), ('legacy', 'Legacy')"),
]

down = [
    orm.RunSQL("DELETE FROM statuses WHERE code IN ('open', 'closed', 'legacy')"),
]
```

Retiring a record that other rows point at is the same: move the references, then delete it.

```python
up = [
    orm.RunSQL("UPDATE tickets SET status_id = :new WHERE status_id = :old", new="closed", old="legacy"),
    orm.RunSQL("DELETE FROM statuses WHERE code = :old", old="legacy"),
]

down = None  # one-way: nothing records which tickets moved
```

If a reference is not moved, the database's foreign keys decide: `RESTRICT` and `NO ACTION` refuse the delete and the migration rolls back. With `CASCADE`, PostgreSQL, MySQL, SQL Server and Oracle delete the referencing rows. SQLite refuses, because migrations there check foreign keys at the end.

The same in Python, with the ORM. `orm.RunPython(fn)` calls `fn(db)` inside the migration's transaction:

```python
from hayabusa import orm
from models import Status, Ticket


def retire_legacy(db):
    Ticket.using(db).filter(status_id="legacy").update(status_id="closed")
    Status.using(db).filter(code="legacy").delete()


up = [orm.RunPython(retire_legacy)]
down = None
```

Query through the `db` you are given. The models are imported as they are when the migration runs, so a migration that uses a column a later model drops stops working. Use `RunSQL` for a migration that has to keep running on new databases for years.

`RunSQL` takes named parameters as `db.execute()` does (see [Raw SQL](#raw-sql)). Give a per-database statement where the SQL differs: `orm.RunSQL({"postgresql": "...", "*": "..."})`. A row with an explicit value in an auto-increment column works on SQLite and MySQL; PostgreSQL does not advance its sequence past it, and SQL Server refuses it. Give lookup tables a primary key you assign (a code, or `orm.Int(primary_key=True)`).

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

orm.migrate(db.models)
orm.upgrade(MIGRATIONS, db)      # orm.apply_migrations is the same function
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
| `RunSQL(sql, **params)` | your own statement, with named parameters; pass a dict keyed by database name for per-database SQL |
| `RunPython(fn)` | call `fn(db)`, for changes to data written with the ORM |
| `RebuildTable(Model)` | recreate the table from the model and copy the data |
| `DropColumn(Model, column)` | **destroys the column's data** |
| `DropTable(Model)` | **destroys the table and its data** |

Each operation takes a model, a table frozen with `orm.table()`, or, where only the name matters, a table name.

On PostgreSQL, SQLite and SQL Server each migration runs in one transaction, up or down: it applies fully or not at all. MySQL and Oracle commit schema changes immediately, so a failure there can leave a migration half applied.

Before you run migrations:

- `hayabusa migrate --sql`, or `dry_run=True` on `orm.upgrade()` and `orm.downgrade()`, returns the SQL without running it.
- `hayabusa migrate check` reports model changes without a file, files not applied, and columns that differ between the models and the database (`orm.diff(db.models)`).
- Back up the database before a migration that drops or alters anything.

When several servers start at once, run migrations from one place (a release step, or one designated server), not from every server.

## Query builder

For queries over tables rather than models (reports, joins the models do not describe, tables without a model), build SQL on the `orm.Database`. Rows come back as dicts. Each method returns a new builder, so a half-built query can be reused.

```python
from hayabusa.orm import Count, Sum, F, Q

top = (db.select("a.name", books=Count("*"), total=Sum("b.price"))
       .from_("books b")
       .join("authors a", "a.id", "b.author_id")          # JOIN authors a ON a.id = b.author_id
       .where(published__isnull=False)
       .group_by("a.name")
       .having(books__gte=2)                              # conditions on the aggregates, by name
       .order_by("-total")
       .limit(10))
top.all()        # [{"name": "Ann", "books": 3, "total": Decimal("61.30")}, ...]
top.first()      # the first row, or None
top.count()      # how many rows the select returns
top.sql()        # (sql, params), for debugging

db.select("b.title", "p.name AS publisher").from_("books b") \
    .join("authors a", "a.id", "b.author_id") \
    .left_join("publishers p", "p.id", "a.publisher_id") \
    .where({"a.name__icontains": "ann"}) \
    .all()
db.select("title").from_("books").where(Q(price__lt=10) | Q(title__startswith="Go")).value()   # first column

db.insert("tags").values({"name": "python"}, {"name": "web"}).execute()           # 2 rows, one transaction
db.insert("tags").values(name="python").on_conflict("name", update=()).execute()  # skip if it exists
db.insert("stock").values(sku="A1", qty=5).on_conflict("sku").execute()           # upsert: sets qty on a match
db.update("books").set(price=F("price") * 2).where(author_id=7).execute()         # -> rows changed
db.delete("books").where(published__lt=cutoff).execute()                          # -> rows deleted
```

- `where` takes the same lookups as model queries (`price__lt`, `title__icontains`, `id__in`, ...), `Q` objects, and dicts for qualified names (`{"b.price__lt": 10}`), which a keyword cannot spell. `F("b.cost")` compares with another column.
- Names are `column`, `table.column`, `table.*` or `*`, and with an alias `"books b"` or `"b.title AS t"`. They are checked and quoted; anything else (a function, a subquery) raises `ValueError`, so write that query with `db.query`. Values are always bound parameters.
- Aggregates are keyword arguments of `select` (`n=Count("*")`, `Sum("b.price")`, `Count("b.author_id", distinct=True)`); `having` and `order_by` refer to them by name.
- `join(table, left, right)` and `left_join(...)` join on `left = right`.
- Writes run with `.execute()`, which returns the driver's row count. A builder that never runs `.execute()` does nothing. `update` and `delete` without `where` touch every row, as in SQL.
- `on_conflict(*columns, update=None)` makes the insert an upsert on those unique columns: on a match it sets every other column given, or the `update=` list; `update=()` keeps the row. MySQL matches on any unique key and counts an updated row as 2.
- Values are sent as given, without the model fields' conversion: a model instance stands for its primary key, and JSON must already be text.

## Raw SQL

For a query neither the models nor the builder should build, write SQL with named parameters and run it on the `orm.Database`. Every value is sent as a bound parameter, never pasted into the SQL, so user input cannot change the statement. Pick the method by what you expect back:

```python
db = orm.Database(os.environ["DATABASE_URL"])

db.query("SELECT id, title FROM books WHERE author_id = :author AND price < :max", author=ann, max=20)
# [{"id": 1, "title": "Go"}, {"id": 3, "title": "Zig"}]       every row, as a dict; [] when none

db.query_one("SELECT id, title FROM books WHERE id = :id", id=1)
# {"id": 1, "title": "Go"}                                     the row, or None

db.query_value("SELECT COUNT(*) FROM books WHERE price < :max", max=20)
# 2                                                            the single value, or None

db.execute("DELETE FROM books WHERE id IN (:ids)", ids=[3, 4, 5])
# 3                                                            the number of rows changed
```

- A model instance stands for its primary key (`author=ann`).
- A list or tuple expands to one parameter per item, for `IN (:ids)`. An empty list is an error.
- A name in the SQL without a value, or a value whose name is not in the SQL, raises `ValueError`.
- `:name` inside a quoted string is left alone, and so is a PostgreSQL cast such as `price::text`.
- Table and column names cannot be parameters. Write them in the SQL.
- `query_one` and `query_value` raise `orm.MultipleObjectsReturned` when more than one row comes back, and `query_value` raises `ValueError` unless the query returns exactly one column.
- Dict keys are the column names the database reports: give computed and clashing columns an alias (`COUNT(*) AS n`). Two columns with the same name raise `ValueError`. Oracle reports unquoted names in capitals.
- Values come as the driver returns them, without the ORM's field conversion: SQLite returns dates as text, for instance.

Inside a migration, `orm.RunPython(fn)` passes the database to `fn`, and `orm.RunSQL(sql, **params)` runs `db.execute()` for you.
