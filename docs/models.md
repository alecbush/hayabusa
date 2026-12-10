# Models

A model is a class that maps to a table. The class carries the usual ORM functions (`Book.create()`, `Book.filter()`, `Book.get()`, `Book.upsert()`), and each instance is one row (`book.save()`, `book.delete()`). Models read and write through the [`Database`](database.md) they are bound to.

```python
from hayabusa import orm

db = orm.Database("sqlite:///app.db")


class Author(orm.Model):
    name = orm.Text(max_length=100)
    email = orm.Text(max_length=200, unique=True)
    joined = orm.DateTime(auto_now_add=True)


class Book(orm.Model):
    title = orm.Text(max_length=200, index=True)
    price = orm.Decimal(10, 2, default=0)
    author = orm.ForeignKey(Author, related_name="books")


db.bind([Author, Book])
orm.migrate(db.models)                     # create the tables

ann = Author.create(name="Ann", email="ann@example.com")
Book.create(title="Go", price="12.50", author=ann)
for book in Book.filter(price__lt=20).order_by("title"):
    print(book.title, book.author.name)
```

Contents: [Defining models](#defining-models) · [Fields](#fields) · [Creating tables](#creating-tables) · [Create, read, update, delete](#create-read-update-delete) · [Upsert](#upsert) · [Queries](#queries) · [Lookups](#lookups) · [Q and F](#q-and-f) · [Aggregates](#aggregates) · [Relations](#relations) · [Validation and errors](#validation-and-errors) · [Pitfalls](#pitfalls)

## Defining models

```python
class Book(orm.Model):
    __table__ = "library_books"                 # optional: the table name
    __unique_together__ = [("author", "title")] # optional: UNIQUE over several columns
    title = orm.Text(max_length=200)
    author = orm.ForeignKey("Author", related_name="books")
```

- **Table name.** The class name in snake case, plural: `Book` → `books`, `BookTag` → `book_tags`, `Status` → `statuses`. Endings `s`, `x`, `z`, `ch` and `sh` get `es`, others `s` (`Category` → `categorys`). Set `__table__` to choose.
- **Primary key.** Every model gets `id = orm.AutoField()`, an auto-increment integer, unless a field has `primary_key=True`. Use `id = orm.AutoField(big=True)` for a 64-bit key. There are no composite keys, and a `ForeignKey` cannot be the key.
- **References by name.** `ForeignKey("Author")` refers to a model defined later, or to the model itself.
- **No inheritance.** A subclass of a model does not inherit its fields, and there are no abstract models.
- **No `class Meta`.** `__table__` and `__unique_together__` are the only class options.
- **Reserved names.** The query methods listed under [Queries](#queries) (`all`, `filter`, `get`, `count`, `values`, ...) live on the class. A field with one of those names hides that method on its model; use `Book.all().count()` there.

## Fields

```python
class Product(orm.Model):
    sku = orm.Text(max_length=20, unique=True)
    name = orm.Text(max_length=200, index=True)
    price = orm.Decimal(10, 2)
    stock = orm.Int(default=0)
    weight = orm.Float(null=True)
    active = orm.Bool(default=True)
    tags = orm.JSON(default=list)
    photo = orm.Bytes(null=True)
    ref = orm.UUID(default=uuid.uuid4)
    released = orm.Date(null=True)
    opens = orm.Time(null=True)
    created = orm.DateTime(auto_now_add=True)
    updated = orm.DateTime(auto_now=True)
```

| Field | Python value | Accepts on save |
|---|---|---|
| `Int()`, `BigInt()` | `int` | `int`, not `bool` |
| `Float()` | `float` | `int`, `float` or `Decimal`, not `bool` |
| `Decimal(max_digits=12, places=2)` | `decimal.Decimal` with `places` decimals | `int`, `float`, `str` or `Decimal`; rounded half-even to `places`; more than `max_digits` digits is an error. Use it for money. |
| `Text(max_length=None)` | `str` | `str` of at most `max_length` characters |
| `Bool()` | `bool` | `bool` only |
| `DateTime(tz=True, auto_now=False, auto_now_add=False)` | `datetime`, in UTC when `tz=True` | an aware `datetime` (`tz=True`), or a naive one (`tz=False`) |
| `Date()` | `date` | `date`, not `datetime` |
| `Time()` | `time` | `time` |
| `JSON()` | `dict`, `list`, `str`, number, `bool`, `None` | anything `json.dumps` accepts |
| `Bytes()` | `bytes` | `bytes`, `bytearray`, `memoryview` |
| `UUID()` | `uuid.UUID` | a `UUID`, or text that parses as one |
| `AutoField(big=False)` | `int` | set by the database |
| `ForeignKey(to, related_name=None, on_delete="CASCADE")` | the related object | a saved instance, or its key; see [Relations](#relations) |
| `ManyToMany(to, related_name=None, table=None)` | a query set | not a column; see [Relations](#relations) |

Options every field (but `ManyToMany`) takes:

| Option | Default | Meaning |
|---|---|---|
| `null` | `False` | Allow `NULL`. Otherwise the column is `NOT NULL` and saving `None` is an error. |
| `default` | none | A value, or a function called for each new instance. Use `default=list`, never `default=[]`, which every instance would share. Without a default a missing value is `None`. |
| `unique` | `False` | A `UNIQUE` constraint. |
| `index` | `False` | An index on the column. |
| `primary_key` | `False` | Make this field the key instead of `id`. |
| `column` | the attribute name | The column's name in the table. A `ForeignKey`'s column is always `<name>_id`. |

`DateTime`:

- `tz=True` (default): values must be time-zone aware (`datetime.now(timezone.utc)`). They are stored in UTC and come back in UTC.
- `auto_now_add=True`: set to now on the first save, **overwriting** any value you gave. Use `default=` to keep your own.
- `auto_now=True`: set to now on every `save()`, `update()` and `upsert()`.

There are no `choices`, `blank` or `validators` options. Check allowed values before saving.

Column types per database:

| Field | SQLite | PostgreSQL | MySQL | SQL Server | Oracle |
|---|---|---|---|---|---|
| `Int` / `BigInt` | `INTEGER` | `INTEGER` / `BIGINT` | `INT` / `BIGINT` | `INT` / `BIGINT` | `NUMBER(10)` / `NUMBER(19)` |
| `Float` | `REAL` | `DOUBLE PRECISION` | `DOUBLE` | `FLOAT` | `BINARY_DOUBLE` |
| `Decimal` | `DECIMAL(m,p)` | `NUMERIC(m,p)` | `DECIMAL(m,p)` | `DECIMAL(m,p)` | `NUMBER(m,p)` |
| `Text` | `VARCHAR(n)` / `TEXT` | `VARCHAR(n)` / `TEXT` | `VARCHAR(n)` / `LONGTEXT` | `NVARCHAR(n)` / `NVARCHAR(MAX)` | `VARCHAR2(n CHAR)` / `CLOB` |
| `Bool` | `INTEGER` | `BOOLEAN` | `TINYINT(1)` | `BIT` | `NUMBER(1)` |
| `DateTime` | ISO text | `TIMESTAMPTZ` | `DATETIME(6)`, in UTC | `DATETIMEOFFSET` | `TIMESTAMP WITH TIME ZONE` |
| `Date` / `Time` | ISO text | `DATE` / `TIME` | `DATE` / `TIME(6)` | `DATE` / `TIME` | `DATE` / `VARCHAR2(18)` |
| `JSON` | `TEXT` | `JSONB` | `JSON` | `NVARCHAR(MAX)` | `CLOB` |
| `Bytes` | `BLOB` | `BYTEA` | `LONGBLOB` | `VARBINARY(MAX)` | `BLOB` |
| `UUID` | `TEXT` | `UUID` | `CHAR(36)` | `UNIQUEIDENTIFIER` | `VARCHAR2(36)` |

A `Text` without `max_length` that is unique or indexed gets a length where the database needs one: 255 on MySQL, 450 on SQL Server, 4000 on Oracle.

## Creating tables

```python
orm.migrate(db.models)
```

`migrate()` creates missing tables (with the link tables of many-to-many fields) and adds missing columns and indexes. It never drops, renames or changes anything, so it is safe to run on every start. Adding a `NOT NULL` column to a table that has rows needs a constant `default`.

| Function | Effect |
|---|---|
| `orm.migrate(models, db=None, dry_run=False)` | As above; returns the SQL. `dry_run=True` only returns it. |
| `orm.diff(models, db=None)` | `{"missing_tables": [...], "missing_columns": {...}, "extra_columns": {...}}`; changes nothing. |
| `orm.drop_tables(models, db=None)` | Drops the tables. Destroys data; meant for tests. |
| `orm.create_table_sql(model, db.dialect)` | The `CREATE TABLE` and `CREATE INDEX` statements. |

`db` defaults to the database the models are bound to. For renames, drops and type changes, use [migrations](migrations.md).

## Create, read, update, delete

```python
ann = Author.create(name="Ann", email="ann@example.com")     # INSERT, returns the saved instance

book = Book(title="Fast Python", price="29.90", author=ann)   # nothing saved yet
book.save()                                                   # INSERT; fills book.id
book.price += 5
book.save()                                                   # UPDATE every column
book.save(update_fields=["price"])                            # UPDATE only price

book = Book.get(id=1)                                         # exactly one row, or an exception
book.refresh()                                                # reload from the database
book.delete()                                                 # DELETE this row

author, created = Author.get_or_create(email="bob@example.com", defaults={"name": "Bob"})
Book.bulk_create([Book(title=t, author=ann) for t in titles])
```

Instances:

| API | Effect |
|---|---|
| `Model(**fields)` | A new, unsaved instance. Takes field names, or `<fk>_id` for foreign keys. Missing fields get their default. An unknown name raises `TypeError`. |
| `obj.save(db=None, update_fields=None)` | Validates, then `INSERT`s a new object (filling in its key) or `UPDATE`s a loaded one. Returns `obj`. |
| `obj.delete(db=None)` | Deletes the row by primary key. The database's foreign keys handle cascades. |
| `obj.refresh()` | Reloads every field and forgets cached related objects. Returns `obj`. |
| `obj.pk` | The primary key, or `None` before the first save. |
| `obj.to_dict()` | `{attribute: value}` for every column; a foreign key appears as `author_id`. `c.json(obj)` uses it. |
| `obj.full_clean()` | Validates every field without saving; raises `ValidationError`. |
| `a == b` | Same model and same, non-`None` primary key. |

On the class:

| API | Effect |
|---|---|
| `Model.create(**fields)` | `Model(**fields).save()`. |
| `Model.get(*q, **lookups)` | The one matching row. None raises `Model.DoesNotExist`, several raise `Model.MultipleObjectsReturned`. |
| `Model.get_or_create(defaults=None, **lookups)` | `(obj, created)`: `get(**lookups)`, or `create(**lookups, **defaults)` when there is none. Safe when two requests race. |
| `Model.upsert(on, update=None, **fields)` | Insert, or update the row that matches on `on`. See [Upsert](#upsert). |
| `Model.bulk_create(objs)` | Validates and inserts every object in one transaction, and fills in their keys. Returns the list. |

`update` and `delete` for many rows run on a query: `Book.filter(...).update(...)`, `Book.filter(...).delete()`, `Book.all().delete()`.

Never pass a request body straight into a model (`Book.create(**c.req.json())`): a client could set any column. Pick the fields you accept, or parse it with a [schema](schemas.md) first. And `to_dict()` returns every column, password hashes included: send only the fields a client may see.

## Upsert

```python
author = Author.upsert(on="email", email="ann@example.com", name="Ann B.")
```

`upsert` is one statement: it inserts the row, or, when a row with the same `on` fields already exists, updates that row instead, so two requests racing on the same key do not create two rows.

| Argument | Meaning |
|---|---|
| `on` | A field name or a list of them. They need a unique constraint (`unique=True` or `__unique_together__`). |
| `update=None` | On a match, set every field you passed except `on`, plus `auto_now` fields. |
| `update=["name"]` | On a match, set only these fields. |
| `update=()` | On a match, change nothing: keep the existing row. |
| `**fields` | The row, as for `create()`. It is validated the same way; fields not given take their defaults when the row is inserted. |

It returns the row as it is afterwards, read back by its `on` values. Fields not set by the update (here `joined`) keep their stored values.

```python
c = Counter.upsert(on=("day", "page"), day=today, page="/", hits=1)                  # insert or reset
tag = Tag.upsert(on="name", update=(), name="python")                               # get or insert, atomically
user = User.upsert(on="email", update=["last_seen"], email=e, name=n, last_seen=now)  # name only on insert
```

To add to a value on a match instead, run a query: `Counter.filter(day=today, page="/").update(hits=F("hits") + 1)`. The same upsert over a table without a model is [`db.insert(...).on_conflict(...)`](database.md#upsert), which also lists the SQL each database gets.

## Queries

The model class starts a query. A query set is lazy: nothing runs until you loop over it, slice it, or call a method that needs a result. Each method returns a new query set and leaves the old one as it was.

```python
cheap = Book.filter(price__lt=20)
recent = cheap.exclude(published=None).order_by("-published", "title")
for book in recent[:10]:
    ...
```

The query methods are called on the class, never on an instance: `ann.filter(...)` raises `AttributeError`, because it would read as a query about that one row.

### Building a query

| Method | Effect |
|---|---|
| `Model.all()` | Every row. |
| `filter(*q, **lookups)` | Rows that match; calls AND together. See [Lookups](#lookups). |
| `exclude(*q, **lookups)` | Rows that do not match. |
| `order_by(*keys)` | Sort by field paths (`"author__name"`) or annotations; `-` first for descending. Replaces earlier ordering. Without it, row order is undefined. |
| `distinct()` | `SELECT DISTINCT`. |
| `limit(n)`, `offset(n)`, `qs[a:b]` | A slice. Slice once, from an unsliced query. |
| `select_related(*paths)` | Load foreign keys in the same query, with a join. |
| `prefetch_related(*names)` | Load reverse foreign keys and many-to-many in one extra query each. |
| `annotate(**aggregates)` | Add an aggregate per row, as an attribute. See [Aggregates](#aggregates). |
| `values(*paths)` | Rows as dicts. Paths may cross relations: `"author__name"`. |
| `values_list(*paths, flat=False)` | Rows as tuples; with `flat=True` and one path, plain values. |
| `using(db)` | Run on another `Database`. |

### Running a query

| Method | Returns |
|---|---|
| `for obj in qs`, `list(qs)`, `len(qs)`, `bool(qs)` | The rows. The query set then caches them. |
| `qs[i]` | One row; `IndexError` when there is none. |
| `get(*q, **lookups)` | The one matching row, or `DoesNotExist` / `MultipleObjectsReturned`. |
| `first()` | The first row (by primary key if unordered), or `None`. |
| `count()` | The number of rows, with `SELECT COUNT(*)`. |
| `exists()` | `True` if any row matches. |
| `aggregate(**aggregates)` | A dict of aggregates over the matching rows. |
| `update(**values)` | Updates every matching row in one statement; returns the count. Values are validated; `F` expressions are allowed; `auto_now` fields are set. `save()` is not called. |
| `delete()` | Deletes every matching row in one statement; returns the count. |
| `create(**fields)`, `get_or_create(...)`, `upsert(...)`, `bulk_create(objs)` | As on the class. |
| `raw(sql, params)` | Instances from your own `SELECT`, with the driver's placeholders: `?` on SQLite and SQL Server, `$1` on PostgreSQL, `%s` on MySQL, `:1` on Oracle. Select every column. |
| `sql()` | `(sql, params)`, without running it. |

Every one of them except `update` and `delete` is also on the class: `Book.count()`, `Book.first()`, `Book.values("title")`.

```python
Book.filter(author=ann).count()
Book.filter(title="X").exists()
Book.order_by("price").first()
Book.values("title", "author__name")                   # [{"title": ..., "author__name": ...}, ...]
Book.values_list("title", flat=True)                   # ["Go", "Zig", ...]
Book.filter(published__lt=cutoff).update(active=False)
Book.filter(active=False).delete()
Book.raw("SELECT * FROM books WHERE price > ?", [10])
Book.filter(price__gt=10).sql()
```

## Lookups

A lookup is `field=value` or `field__<lookup>=value`. A double underscore also follows relations: `Book.filter(author__name="Ann")`, `Author.filter(books__tags__name="python")`.

| Lookup | SQL | Notes |
|---|---|---|
| `field=v`, `field__exact=v` | `= v` | `None` means `IS NULL`; an instance means its key. |
| `field__ne=v` | `<> v` | Rows where the column is `NULL` never match. |
| `field__gt`, `__gte`, `__lt`, `__lte` | `>`, `>=`, `<`, `<=` | |
| `field__in=[...]` | `IN (...)` | An empty list matches nothing. |
| `field__range=(lo, hi)` | `BETWEEN lo AND hi` | Inclusive. |
| `field__isnull=True` | `IS NULL` | `False`: `IS NOT NULL`. |
| `field__contains`, `__startswith`, `__endswith` | `LIKE` | The value must be text; `%` and `_` in it are matched literally. SQLite's `LIKE` ignores ASCII case. |
| `field__iexact`, `__icontains`, `__istartswith`, `__iendswith` | the same, ignoring case | |

A foreign key can be compared with an instance or a key: `filter(author=ann)`, `filter(author_id=1)`, `filter(author__id=1)` (no join). A field or lookup that does not exist raises `ValueError`, so a typo cannot silently match everything.

## Q and F

`Q` combines conditions with `|` (or), `&` (and) and `~` (not). `F` refers to a column, in comparisons and updates:

```python
from hayabusa.orm import Q, F

Book.filter(Q(price__lt=10) | Q(title__icontains="free"), ~Q(author=ann))
Product.filter(stock__lt=F("reorder_level"))
Book.filter(author=ann).update(price=F("price") * 2)        # one UPDATE statement
Product.filter(id=pid, stock__gte=1).update(stock=F("stock") - 1)
```

Expressions use `+`, `-`, `*` and `/` between `F` objects and values, either way round: `100 - F("stock")`.

## Aggregates

```python
from hayabusa.orm import Avg, Count, Max, Min, Sum

Book.aggregate(n=Count("id"), average=Avg("price"), top=Max("price"))
# {"n": 3, "average": Decimal(...), "top": Decimal(...)}

for a in Author.annotate(n=Count("books")).filter(n__gte=2).order_by("-n"):
    print(a.name, a.n)

Book.values("author__name").annotate(total=Sum("price"))   # GROUP BY author name
# [{"author__name": "Ann", "total": Decimal("42.50")}, ...]
```

- `Count`, `Sum`, `Avg`, `Min` and `Max` take a field path (`"price"`, `"books"`, `"books__price"`, or `"*"`) and `distinct=False`.
- Results have the same type on every database: `Count` is an `int` (0 with no rows); `Sum`, `Min` and `Max` have the field's type; `Avg` is a `float`, or a `Decimal` for decimal fields. With no rows, all but `Count` are `None`.
- `filter()` on an annotation name becomes `HAVING`.
- `aggregate()` ignores slicing and ordering.

For grouping that the models do not describe, use the [query builder](database.md#aggregates).

## Relations

### Foreign keys

```python
class Book(orm.Model):
    author = orm.ForeignKey(Author, related_name="books", on_delete="CASCADE")
```

| Argument | Meaning |
|---|---|
| `to` | The target model, or its class name as a string. |
| `related_name` | The reverse accessor on the target. Default: `<model>_set` (`book_set`). `"+"`: none. |
| `on_delete` | What the database does to these rows when the target row is deleted: `"CASCADE"` (delete them), `"SET NULL"` (needs `null=True`), `"RESTRICT"` or `"NO ACTION"` (refuse the delete). |

```python
book.author              # the Author; loaded on first access, then cached
book.author_id           # the raw key, no query
book.author = bob        # an instance (saved) or None; book.author_id = 2 also works
ann.books                # a query set: ann.books.filter(price__lt=10), ann.books.count()
ann.books.create(title="New")      # author is filled in
```

The column is `<name>_id` and gets an index. A one-to-one relation is `ForeignKey(..., unique=True)`.

### Many-to-many

```python
class Book(orm.Model):
    tags = orm.ManyToMany(Tag, related_name="books")
```

A link table, `books_tags` (or `table=`), holds one row per link; `migrate()` creates it. Both accessors return query sets with these extra methods:

```python
book.tags.add(python, web)         # instances or keys; existing links are skipped
book.tags.remove(web)
book.tags.set([python])            # exactly these
book.tags.clear()
book.tags.create(name="new")       # create a Tag and link it
python.books.all()                 # the reverse side
Book.filter(tags__name="python")   # filter through the link
```

### Loading related rows

Loading a relation inside a loop runs one query per row. Load it up front:

```python
for b in Book.select_related("author"):          # one query with a JOIN; for foreign keys
    b.author.name
for a in Author.prefetch_related("books"):       # one extra query for all authors; for reverse and many-to-many
    [b.title for b in a.books]
```

`select_related` paths can chain foreign keys (`"author__publisher"`). `prefetch_related` takes relations of this model only.

## Validation and errors

Saving validates every field first. A bad or missing value raises `orm.ValidationError`, whose `errors` is a dict of field name to message, with every failing field. `create`, `bulk_create`, `upsert` and `update` validate too. A broken unique, foreign-key or not-null rule in the database raises `orm.IntegrityError`.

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

| Exception | Raised when |
|---|---|
| `ValidationError` (a `ValueError`) | A value does not fit its field, or a required one is missing. |
| `DoesNotExist` | `get()` or `refresh()` finds no row, or a foreign key points at a missing row. Each model has its own subclass: `except Book.DoesNotExist`. |
| `MultipleObjectsReturned` | `get()` finds more than one row. `Book.MultipleObjectsReturned` also works. |
| `IntegrityError` | The database refused a write for a constraint. A subclass of `DatabaseError`. |
| `DatabaseError` | Any other database failure. See [Database errors](database.md#errors). |
| `ValueError` | An unknown field or lookup, a bad slice, linking an unsaved object. |
| `TypeError` | An unknown field passed to `Model()`, a non-aggregate in `annotate()`. |
| `AttributeError` | A query method called on an instance, or assigning to a many-to-many field. |
| `RuntimeError` | The model is not bound to a database. |

## Pitfalls

- **Database calls block.** Mark every handler that uses models with `@threaded`; see [Concurrency](concurrency.md).
- **`ne` and `exclude` skip `NULL`s.** `filter(x__ne=3)` and `exclude(x=3)` leave out rows where `x` is `NULL`; add `| Q(x=None)` to keep them. `exclude()` with no arguments matches nothing.
- **Joins through to-many relations repeat rows.** `Author.filter(books__price__gt=1)` returns an author once per matching book. Add `.distinct()`. `count()` already counts each row once.
- **Slice once.** `qs[:5][2:]` does not give 3 rows. And `update()` or `delete()` on an ordered slice affects arbitrary rows: fetch the keys first, then `filter(id__in=ids)`.
- **Paginate with `order_by`.** Without it, row order is undefined.
- **`save()` of a row deleted elsewhere** updates nothing and raises nothing.
- **Strict types.** `Bool` needs a real `bool` and `Int` refuses `bool` and text: convert form values such as `"1"` and `"on"` first. `DateTime` needs aware datetimes; `Date` refuses a `datetime`.
- **Mutable defaults are shared:** `default=list`, not `default=[]`.
- **`bulk_create` runs one `INSERT` per row**, inside one transaction.
- **`upsert` needs a unique constraint** on its `on` fields. On MySQL it matches any unique key of the table.
- **A field named like a query method** (`count`, `values`, `first`) hides that method on its model.
