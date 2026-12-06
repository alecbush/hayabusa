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

`orm.migrate()` covers adding tables and columns. Everything else is an explicit, named migration that runs once:

```python
MIGRATIONS = [
    orm.Migration("0001_rename_title", orm.RenameColumn(Book, "name", "title")),
    orm.Migration("0002_price_to_decimal", orm.AlterColumn(Book, "price")),
    orm.Migration("0003_backfill_slugs", orm.RunSQL("UPDATE books SET slug = lower(title) WHERE slug IS NULL")),
    orm.Migration("0004_drop_legacy", orm.DropColumn(Book, "legacy_code")),
]

orm.migrate(MODELS)
orm.apply_migrations(MIGRATIONS)
```

Applied names are recorded in the `orm_migrations` table, so each migration runs once per database. Never edit or reorder a migration that has run somewhere; add a new one.

| Operation | Effect |
|---|---|
| `RenameColumn(Model, old, new)` | rename, keeping the data |
| `AlterColumn(Model, field)` | change a column's type and nullability to match the model |
| `AddIndex(Model, *fields, unique=False)` | add an index |
| `RenameTable(old, new)` | rename a table |
| `CreateTables(*models)` | same as `migrate()`, at a fixed point in the sequence |
| `RunSQL(sql)` | your own statement; pass a dict keyed by database name for per-database SQL |
| `RebuildTable(Model)` | recreate the table from the model and copy the data |
| `DropColumn(Model, column)` | **destroys the column's data** |
| `DropTable(Model)` | **destroys the table and its data** |

On PostgreSQL, SQLite and SQL Server each migration runs in one transaction: it applies fully or not at all. MySQL and Oracle commit schema changes immediately, so a failure there can leave a migration half applied.

Before you run migrations:

- `orm.apply_migrations(MIGRATIONS, dry_run=True)` returns the SQL without running it.
- `orm.diff(MODELS)` reports tables and columns that differ between the models and the database.
- Back up the database before a migration that drops or alters anything.

When several servers start at once, run migrations from one place (a release step, or one designated server), not from every server.

## Raw SQL

For a query the ORM should not build, run SQL on the database object. Placeholders are the database's own (`$1` on PostgreSQL, `?` on SQLite), and values are still sent as bound parameters:

```python
db = orm.connect(os.environ["DATABASE_URL"])
result = db.execute("SELECT id, name FROM users WHERE id = $1", (7,))
result.columns, result.rows, result.rowcount      # ["id", "name"], [[7, "Ann"]], 1
```
