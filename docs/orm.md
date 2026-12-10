# ORM

`hayabusa.orm` maps classes to tables. It works with PostgreSQL, SQLite, MySQL/MariaDB, SQL Server and Oracle.

```python
from hayabusa import orm
from hayabusa.db import Database

db = Database("sqlite:///app.db")

class Author(orm.Model):
    name = orm.Text(max_length=100)

db.bind([Author])        # Author now reads and writes through db
```

`Database` comes from `hayabusa.db`, which also runs [raw SQL](#raw-sql) without models. `db.bind(models)` makes each model, and the link tables of its many-to-many fields, use that database. A model uses one database at a time; bind once at startup, after the models are defined. `db.models` lists what is bound. A model that is not bound raises `RuntimeError` on its first query.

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

`migrate` uses the database the models are bound to (or `db=` when given). It creates missing tables and adds missing columns and indexes. It never drops or changes anything, so it is safe to run on every start. For renames, drops and type changes see [Migrations](migrations.md).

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
- Each worker process has its own connections. A connection opened before the workers start (by `migrations.upgrade(db)` or `orm.migrate()` in `__main__`, for instance) stays with the master and is never shared.
- A connection that breaks is replaced on the next query. Queries are never retried automatically, because repeating a write is not always safe.
- After a failed connection attempt, further attempts fail at once for two seconds with `orm.DatabaseError` instead of each request waiting for the timeout. This keeps the site responsive while the database is down.
- PostgreSQL URLs accept `connect_timeout` (default 5 seconds, at least 2), `query_timeout` (default 10 seconds) and `sslmode` (`disable`, `require`, `verify-full`) as query parameters. Use `sslmode=verify-full` across any network you do not control; it checks the server's certificate against the system's certificate authorities unless `sslrootcert` names a file. `query_timeout` makes the server cancel a statement that runs longer, and TCP keepalives drop a connection whose server no longer answers.
- By default a process opens one connection per thread that queries: up to `threads + 1` per worker (65 with the default `threads=64`). Add `max_connections=N` to the URL to cap what one worker process opens: `postgresql://app@db/app?max_connections=10`. A thread keeps its connection while a statement or a `db.transaction()` block runs; in between, another thread may take it over, so connections are shared without being reopened. When all N are in use, a query waits up to `pool_timeout` seconds (default 5) and then raises `orm.DatabaseError`. The database must allow `servers x workers x N` connections in total.
- With SQLite, use a file. `sqlite:///:memory:` gives every thread its own separate empty database.

To use more than one database, bind each group of models to its own `Database`; each has its own [migrations folder](migrations.md#several-databases). For a single query on another database, pass it: `Book.objects.using(replica).filter(...)`, `book.save(db=archive)`.

## Migrations

`orm.migrate()` covers adding tables and columns, and is enough while a project is young. For renames, drops, type changes and data changes there are migration files: plain SQL in `up(db)` and `down(db)` functions. `hayabusa makemigrations` compares the models with the database and writes the new tables, new columns and dropped columns; you write the rest. See [Migrations](migrations.md).

## Raw SQL

For a query the ORM should not build, write SQL with named parameters and run it on the `Database`. This needs no models: an app can use `hayabusa.db` alone. Every value is sent as a bound parameter, never pasted into the SQL, so user input cannot change the statement. Pick the method by what you expect back:

```python
from hayabusa.db import Database

db = Database(os.environ["DATABASE_URL"])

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

A migration file's `up(db)` and `down(db)` get the database and call these same methods.
