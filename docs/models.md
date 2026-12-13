# Models

A model is a class that maps to a table. Its annotations are the columns. The class starts queries (`Book.where(...)`, `Book.get(...)`, `Book.create(...)`), and each instance is one row (`book.save()`, `book.delete()`). Models read and write through the [`Database`](database.md) they are bound to.

```python
from datetime import date, datetime
from decimal import Decimal

from hayabusa.db import Database, Model, col, fn, migrate, ref

db = Database("sqlite:///app.db")


class Author(Model):
    name: str = col(max_length=100)
    email: str = col(max_length=200, unique=True)
    joined: datetime = col(auto_now_add=True)


class Book(Model):
    title: str = col(max_length=200, index=True)
    price: Decimal = col(digits=10, places=2, default=0)
    published: date | None
    author: Author = ref(backref="books")


db.bind(Author, Book)
migrate(db.models)                     # create the tables

ann = Author.create(name="Ann", email="ann@example.com")
Book.create(title="Go", price="12.50", author=ann)
for book in Book.where(Book.price < 20).order(Book.title).include(Book.author):
    print(book.title, book.author.name)
```

Contents: [Defining models](#defining-models) · [Fields](#fields) · [Creating tables](#creating-tables) · [Create, read, update, delete](#create-read-update-delete) · [Upsert](#upsert) · [Queries](#queries) · [Conditions](#conditions) · [Selecting columns and aggregates](#selecting-columns-and-aggregates) · [Relations](#relations) · [Validation and errors](#validation-and-errors) · [Pitfalls](#pitfalls)

## Defining models

```python
class Review(Model):
    __table__ = "book_reviews"                 # optional: the table name
    __unique_together__ = [("book", "stars")] # optional: UNIQUE over several columns
    stars: int = 5
    book: "Book" = ref(backref="reviews")                # a string: a model defined later, or this one
```

- **Table name.** The class name in snake case, plural: `Book` → `books`, `BookTag` → `book_tags`, `Status` → `statuses`. Endings `s`, `x`, `z`, `ch` and `sh` get `es`, others `s` (`Category` → `categorys`). Set `__table__` to choose.
- **Primary key.** Every model gets `id`, an auto-increment integer, unless a field has `primary_key=True`. Write `id = AutoField(big=True)` for a 64-bit key (import `AutoField` from `hayabusa.db`). There are no composite keys, and a reference cannot be the key.
- **References by name.** `author: "Author"` refers to a model defined later, or to the model itself (`parent: "Node | None" = ref(backref="children")`).
- **No inheritance.** A subclass of a model does not inherit its fields, and there are no abstract models.
- **No `class Meta`.** `__table__` and `__unique_together__` are the only class options.
- **Reserved names.** A field or backref cannot have the name of a model or column method (`where`, `get`, `save`, `desc`, `contains`, ...). The class raises `TypeError` when it is defined; store the column under another attribute with `col(column="where")`.

## Fields

The annotation is the column's type. `col(...)` adds options; without options, leave it out.

```python
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID


class Product(Model):
    sku: str = col(max_length=20, unique=True)
    name: str = col(max_length=200, index=True)
    price: Decimal = col(digits=10, places=2)
    stock: int = 0                               # a plain value is the default
    views: int = col(big=True, default=0)
    weight: float | None                         # "| None" allows NULL
    active: bool = True
    tags: list[str] = []                         # JSON; each row gets its own copy
    extra: dict[str, Any] = {}
    photo: bytes | None
    code: UUID = col(default=uuid.uuid4)         # a function is called for each new row
    released: date | None
    opens: time | None
    created: datetime = col(auto_now_add=True)
    updated: datetime = col(auto_now=True)
```

| Annotation | Options in `col()` | Accepts on save |
|---|---|---|
| `int` | `big=True` for 64 bits | `int`, not `bool` |
| `float` | | `int`, `float` or `Decimal`, not `bool` |
| `Decimal` | `digits=12`, `places=2` | `int`, `float`, `str` or `Decimal`; rounded half-even to `places`; more than `digits` digits is an error. Use it for money. |
| `str` | `max_length=None` | `str` of at most `max_length` characters |
| `bool` | | `bool` only |
| `datetime` | `tz=True`, `auto_now`, `auto_now_add` | an aware `datetime` (`tz=True`), or a naive one (`tz=False`) |
| `date` | | `date`, not `datetime` |
| `time` | | `time` |
| `dict`, `list`, `dict[...]`, `list[...]`, `Any` | | anything `json.dumps` accepts; stored as JSON |
| `bytes` | | `bytes`, `bytearray`, `memoryview` |
| `UUID` | | a `UUID`, or text that parses as one |
| a model: `Author` | written with `ref(...)` | a saved instance, or its key; see [Relations](#relations) |
| `list[Tag]`, with `many(...)` | | not a column; see [Relations](#relations) |

An annotation that is none of these raises `TypeError` when the class is defined.

Options every `col()` takes:

| Option | Default | Meaning |
|---|---|---|
| `default` | none | A value, or a function called for each new instance. A list or dict default is copied for each instance. Without a default a missing value is `None`, which a column that is not nullable refuses on save. |
| `unique` | `False` | A `UNIQUE` constraint. |
| `index` | `False` | An index on the column. |
| `primary_key` | `False` | Make this field the key instead of `id`. |
| `column` | the attribute name | The column's name in the table. A reference's column is always `<name>_id`. |

`NULL` is allowed exactly when the annotation says `| None` (or `Optional[...]`).

`datetime`:

- `tz=True` (default): values must be time-zone aware (`datetime.now(timezone.utc)`). They are stored in UTC and come back in UTC.
- `auto_now_add=True`: set to now on the first save, **overwriting** any value you gave. Use `default=` to keep your own.
- `auto_now=True`: set to now on every `save()`, `update()` and `upsert()`.

There are no `choices`, `blank` or `validators` options. Check allowed values before saving.

Column types per database:

| Annotation | SQLite | PostgreSQL | MySQL | SQL Server | Oracle |
|---|---|---|---|---|---|
| `int` / `int` with `big=True` | `INTEGER` | `INTEGER` / `BIGINT` | `INT` / `BIGINT` | `INT` / `BIGINT` | `NUMBER(10)` / `NUMBER(19)` |
| `float` | `REAL` | `DOUBLE PRECISION` | `DOUBLE` | `FLOAT` | `BINARY_DOUBLE` |
| `Decimal` | `DECIMAL(m,p)` | `NUMERIC(m,p)` | `DECIMAL(m,p)` | `DECIMAL(m,p)` | `NUMBER(m,p)` |
| `str` | `VARCHAR(n)` / `TEXT` | `VARCHAR(n)` / `TEXT` | `VARCHAR(n)` / `LONGTEXT` | `NVARCHAR(n)` / `NVARCHAR(MAX)` | `VARCHAR2(n CHAR)` / `CLOB` |
| `bool` | `INTEGER` | `BOOLEAN` | `TINYINT(1)` | `BIT` | `NUMBER(1)` |
| `datetime` | ISO text | `TIMESTAMPTZ` | `DATETIME(6)`, in UTC | `DATETIMEOFFSET` | `TIMESTAMP WITH TIME ZONE` |
| `date` / `time` | ISO text | `DATE` / `TIME` | `DATE` / `TIME(6)` | `DATE` / `TIME` | `DATE` / `VARCHAR2(18)` |
| `dict`, `list`, `Any` | `TEXT` | `JSONB` | `dict`, `list`, `Any` | `NVARCHAR(MAX)` | `CLOB` |
| `bytes` | `BLOB` | `BYTEA` | `LONGBLOB` | `VARBINARY(MAX)` | `BLOB` |
| `UUID` | `TEXT` | `UUID` | `CHAR(36)` | `UNIQUEIDENTIFIER` | `VARCHAR2(36)` |

A `str` without `max_length` that is unique or indexed gets a length where the database needs one: 255 on MySQL, 450 on SQL Server, 4000 on Oracle.

On Oracle a `str` without `max_length` (and not unique or indexed) is a `CLOB`. Oracle cannot compare a `CLOB` with `=` or in `distinct()`: give a column you filter on a `max_length`.

## Creating tables

```python
migrate(db.models)
```

`migrate()` creates missing tables (with the link tables of many-to-many fields) and adds missing columns and indexes. It never drops, renames or changes anything, so it is safe to run on every start. Adding a `NOT NULL` column to a table that has rows needs a constant `default`.

| Function | Effect |
|---|---|
| `migrate(models, db=None, dry_run=False)` | As above; returns the SQL. `dry_run=True` only returns it. |
| `diff(models, db=None)` | `{"missing_tables": [...], "missing_columns": {...}, "extra_columns": {...}}`, plus `"missing_foreign_keys": {...}` when a foreign key column has no constraint; changes nothing. |
| `drop_tables(models, db=None)` | Drops the tables. Destroys data; meant for tests. |
| `create_table_sql(model, db.dialect)` | The `CREATE TABLE` and `CREATE INDEX` statements. |

`db` defaults to the database the models are bound to. For renames, drops and type changes, use [migrations](migrations.md).

## Create, read, update, delete

```python
ann = Author.create(name="Ann", email="ann@example.com")     # INSERT, returns the saved instance

book = Book(title="Fast Python", price="29.90", author=ann)   # nothing saved yet
book.save()                                                   # INSERT; fills book.id
book.price += 5
book.save()                                                   # UPDATE books SET price = ... : only what changed

book = Book.get(1)                                            # by primary key: exactly one row, or NotFound
book = Book.get(title="Go")                                   # or by conditions
book.refresh()                                                # reload from the database
book.delete()                                                 # DELETE this row

Book.insert(Book(title="A", author=ann), {"title": "B", "author": ann})    # many rows, one transaction
```

Instances:

| API | Effect |
|---|---|
| `Model(**fields)` | A new, unsaved instance. Takes field names, or `<name>_id` for references. Missing fields get their default. An unknown name raises `TypeError`. |
| `obj.save(db=None)` | Validates, then `INSERT`s a new object (filling in its key) or `UPDATE`s a loaded one. Returns `obj`. |
| `obj.delete(db=None)` | Deletes the row by primary key. The database's foreign keys handle cascades. |
| `obj.refresh()` | Reloads every field and forgets loaded related objects. Returns `obj`. |
| `obj.pk` | The primary key, or `None` before the first save. |
| `obj.to_dict()` | `{attribute: value}` for every column; a reference appears as `author_id`. `c.json(obj)` uses it. |
| `obj.full_clean()` | Validates every field without saving; raises `ValidationError`. |
| `a == b` | Same model and same, non-`None` primary key. |

`save()` on a loaded row writes only the columns you assigned since it was loaded, plus JSON columns (a list or dict can change in place) and `auto_now` columns. Two requests that change different columns of one row therefore do not overwrite each other. With nothing changed, `save()` sends nothing.

On the class:

| API | Effect |
|---|---|
| `Model.create(**fields)` | `Model(**fields).save()`. |
| `Model.get(pk)`, `Model.get(*conditions, **equal)` | The one matching row. None raises `Model.NotFound`, several raise `Model.MultipleFound`. |
| `Model.all()` | Every row, as a list. |
| `Model.where(*conditions, **equal)` | A [query](#queries). `Model.where()` is the query for every row. |
| `Model.insert(*rows)` | Validates and inserts instances or dicts in one transaction, and fills in their keys. Returns the instances. |
| `Model.upsert(values, conflict=[...], update=None)` | Insert, or update the row that is already there. See [Upsert](#upsert). |
| `Model.using(db)` | A query on another database than the bound one. |

These names exist on the class only: `book.where(...)` raises `AttributeError`.

`update` and `delete` for many rows run on a query: `Book.where(...).update(...)`, `Book.where(...).delete()`.

Never pass a request body straight into a model (`Book.create(**c.req.json())`): a client could set any column. Pick the fields you accept, or parse it with a [schema](schemas.md) first. And `to_dict()` returns every column, password hashes included: send only the fields a client may see.

## Upsert

```python
ann = Author.upsert({"email": "ann@example.com", "name": "Ann B."}, conflict=[Author.email])
```

One statement inserts the row, or updates the row that already has this `email`. It returns the row as it is afterwards. Unlike a get followed by a create, two requests that race cannot both insert.

| Argument | Meaning |
|---|---|
| `values` | A dict of the row's fields. It is validated like any new row. |
| `conflict` | The columns that tell whether the row is already there: column objects or names. They must be the primary key, a `unique` column, or one `__unique_together__` group; anything else raises `ValueError` before the database is asked. |
| `update=None` | On a match, set every field given, except the conflict columns. |
| `update=[Author.name]` | On a match, set only these. |
| `update=()` | On a match, change nothing and return the existing row. This is "get or create". |

`auto_now` columns are set on a match, `auto_now_add` columns only on insert. The SQL per database, and MySQL's rule that it matches on any unique key, are under [Database: Upsert](database.md#upsert).

## Queries

`Book.where(...)` returns a `Query`. Each method that narrows it returns a new query and leaves the old one unchanged. Nothing is sent to the database until you ask for rows, loop over it, or write.

```python
q = Book.where(Book.price < 20)              # no SQL yet
q = q.order(-Book.price).limit(10)           # still none
books = q.all()                              # SELECT ...
for b in q: ...                              # runs it again
```

Building:

| Method | Effect |
|---|---|
| `.where(*conditions, **equal)` | Keep rows where every condition holds. `name=value` is an equality on a field of this model. Calls add up. |
| `.order(*keys)` | `Book.title`, `-Book.price` or `Book.price.desc()`; also names as strings (`"-price"`). Replaces earlier ordering. |
| `.limit(n)`, `.offset(n)` | At most `n` rows, after skipping `n`. |
| `.distinct()` | Drop duplicate rows. |
| `.include(*relations)` | Load related rows with the query. See [Loading related rows](#loading-related-rows). |
| `.lazy()` | Let `book.author` load on first access, one query each. |
| `.select(*columns, **named)` | Only these columns; rows become dicts. See [Selecting columns and aggregates](#selecting-columns-and-aggregates). |
| `.group(*columns)`, `.having(*conditions)` | `GROUP BY` and `HAVING`, with `select()`. |
| `.using(db)` | Run on this database. |
| `.all_rows()` | States that an `update()` or `delete()` without a condition is meant. |

Running:

| Method | Returns |
|---|---|
| `.all()` | A list of every row. |
| `for b in q` | The same rows, one at a time. |
| `.first()` | The first row, or `None`. |
| `.one()` | The only row. None raises `NotFound`, more than one `MultipleFound`. |
| `.get(pk)`, `.get(*conditions, **equal)` | `where(...).one()`. |
| `.count()` | The number of rows, counted by the database. |
| `.exists()` | Whether there is at least one row. |
| `.scalar()` | The first column of the first row, with `select()`. |
| `.sql()` | `(sql, params)`: the statement it would run. |

Writing:

| Method | Effect |
|---|---|
| `.update(values=None, **more)` | Set columns on every matching row, in one statement. Returns the row count. Values are validated; `auto_now` columns are set. `price=Book.price * 2` computes in the database. |
| `.delete()` | Delete every matching row. Returns the row count. |
| `.create(**fields)`, `.insert(*rows)`, `.upsert(...)` | As on the class. |

A query never runs by accident, and never does something broad by accident:

- `if q:`, `len(q)` and `q[0]` raise `TypeError`. Say what you mean: `q.exists()`, `q.count()`, `q.first()`, `q.limit(5).all()`.
- `update()` and `delete()` without a condition raise `ValueError`. To change every row, write `Book.where().all_rows().update(...)`.
- `book.author` on a row whose author was not loaded raises `NotLoaded` instead of quietly running a query per row.

## Conditions

`Book.price` on the class is a column object. Comparing it gives a condition:

```python
Book.where(Book.price < 20, Book.title != "Go")                 # AND
Book.where((Book.price < 10) | (Book.price > 100))              # OR: mind the brackets
Book.where(~Book.title.startswith("Draft"))                     # NOT
Book.where(Book.author.name == "Ann")                           # a column of a related row: joins authors
Book.where(Book.tags.name == "python")                          # through a many-to-many relation
Author.where(Author.books.price > 50)                           # authors with at least one such book
Book.where(author=ann, title="Go")                              # name=value: equality
```

| Condition | SQL |
|---|---|
| `c == v`, `c != v` | `=`, `<>`. With `None`: `IS NULL`, `IS NOT NULL`. |
| `c < v`, `c <= v`, `c > v`, `c >= v` | the same |
| `c.in_(values)` | `IN (...)`. An empty list matches nothing. A `select()` query of one column gives a subquery. |
| `c.between(a, b)` | `BETWEEN a AND b`, both ends included |
| `c.is_null()`, `~c.is_null()` | `IS NULL`, `IS NOT NULL` |
| `c.contains(s)`, `c.startswith(s)`, `c.endswith(s)` | `LIKE`, with `%` and `_` in `s` taken literally. Case-sensitive on PostgreSQL, SQLite and Oracle; on MySQL and SQL Server the column's collation decides, and their default ones ignore case |
| `c.icontains(s)`, `c.istartswith(s)`, `c.iendswith(s)`, `c.iexact(s)` | the same, ignoring case |
| `a & b`, `a \| b`, `~a` | `AND`, `OR`, `NOT` |
| `c + v`, `c - v`, `c * v`, `c / v` | arithmetic, in conditions and in `update()` |

- The other side of a comparison may be another column: `Product.where(Product.stock < Product.reorder_level)`.
- Python's `and`, `or`, `not` and `in` cannot be used on conditions; they raise `TypeError`. Use `&`, `|`, `~` and `.in_()`.
- `&` and `|` bind tighter than comparisons, so each comparison needs its own brackets.
- A model instance as a value stands for its key: `Book.where(author=ann)`.
- A misspelt column is an `AttributeError` (`Book.titel`), or a `ValueError` for a keyword (`where(titel=...)`), at the line that wrote it.
- For a condition these cannot say, use a [`sql(...)` fragment](database.md#fragments): `Book.where(sql("length(:c) > 10", c=Book.title))`.

## Selecting columns and aggregates

`select()` turns rows into dicts of the columns you name:

```python
Book.where(Book.price < 20).select(Book.title, Book.author.name).all()
# [{"title": "Go", "name": "Ann"}, ...]

Book.where().select(Book.title, writer=Book.author.name).first()        # a keyword names the column
# {"title": "Go", "writer": "Ann"}
```

`fn.<name>(...)` is the SQL function of that name. A function needs a name. With `count`, `sum`, `avg`, `min` or `max` in the list, the other columns become the `GROUP BY`:

```python
Book.where().select(n=fn.count(), average=fn.avg(Book.price), top=fn.max(Book.price)).one()
# {"n": 3, "average": Decimal("14.3333333333"), "top": Decimal("20.00")}

Book.where().select(Book.author.name, total=fn.sum(Book.price)).having(fn.count() > 1).order("-total").all()
# [{"name": "Ann", "total": Decimal("42.50")}, ...]            one row per author

Book.where().select(top=fn.max(Book.price)).scalar()                    # Decimal("20.00")
Author.where().select(n=fn.count(Author.books.id, distinct=True)).scalar()
```

- `fn.count()` is `COUNT(*)`. `fn.count(c, distinct=True)` is `COUNT(DISTINCT c)`.
- `sum`, `min` and `max` of a column come back in that column's Python type; `avg` of a `Decimal` column is a `Decimal`.
- Order by a named column with its name as a string: `.order("-total")`.
- Use `.group(...)` only to group by something that is not selected.
- Any other function works the same way: `fn.lower(Book.title)`, `fn.coalesce(Book.price, 0)`.

Joins that the relations do not describe, and tables without a model, are [queries on tables](database.md#queries-on-tables).

## Relations

### References

```python
class Book(Model):
    author: Author = ref(backref="books", on_delete="cascade")
    editor: Author | None = ref(backref="edited", on_delete="set null")
```

| Argument | Meaning |
|---|---|
| annotation | The target model, or its class name as a string. `| None` makes the reference optional. |
| `backref` | The name of the way back, on the target. Default: `<model>_set` (`book_set`). `"+"`: none. |
| `on_delete` | What the database does to these rows when the target row is deleted: `"cascade"` (delete them), `"set null"` (needs `| None`), `"restrict"` or `"no action"` (refuse the delete). |
| `default`, `unique`, `index` | As for `col()`. |

```python
book.author_id           # the key, always there
book.author              # the Author, when the query loaded it
book.author = bob        # a saved instance or None; book.author_id = 2 also works
ann.books                # a query: ann.books.where(Book.price < 10).all(), ann.books.count()
ann.books.create(title="New")      # author is filled in
```

The column is `<name>_id` and gets an index. A one-to-one relation is `ref(unique=True)`.

### Many-to-many

```python
class Book(Model):
    tags: list[Tag] = many(backref="books")
```

A link table, `books_tags` (or `table=`), holds one row per link; `migrate()` creates it. Both sides give a query with these extra methods:

```python
book.tags.add(python, web)         # instances or keys; existing links are skipped
book.tags.remove(web)
book.tags.set([python])            # exactly these
book.tags.clear()
book.tags.create(name="new")       # create a Tag and link it
python.books.all()                 # the reverse side
Book.where(Book.tags.name == "python").all()
```

### Loading related rows

A row does not load its references by itself. Say which ones the query needs:

```python
for b in Book.where().include(Book.author):          # one query, with a JOIN
    b.author.name
for b in Book.where().include(Book.author.publisher):   # chains of references
    b.author.publisher.name
for a in Author.where().include(Author.books):       # one extra query for all authors
    [b.title for b in a.books]

Book.get(1).author                                   # NotLoaded: the query did not include it
```

- A reference that was not included raises `NotLoaded`, whose message names the `include()` to add. A loop that would run one query per row therefore fails the first time it runs, not in production under load.
- `.lazy()` on the query allows it: `Book.where(id=1).lazy().one().author` loads the author on first access, then keeps it. Use it for single rows.
- An optional reference that is `NULL` gives `None` without a query. An object you assigned (`book.author = ann`) is there without a query.
- To-many relations (`ann.books`, `book.tags`) are queries, so they need no `include`; reading one runs a query. `include(Author.books)` loads them for all rows at once, and takes one step only.

## Validation and errors

Saving validates every field first. A bad or missing value raises `ValidationError`, whose `errors` is a dict of field name to message, with every failing field. `create`, `insert`, `upsert` and `update` validate too. A broken unique, foreign-key or not-null rule in the database raises `Conflict`.

```python
from hayabusa.db import Conflict, NotFound, ValidationError

@app.onError
def on_error(err, c):
    if isinstance(err, ValidationError):
        return c.json({"errors": err.errors}, 422)
    if isinstance(err, NotFound):
        return c.json({"error": "not found"}, 404)
    if isinstance(err, Conflict):
        return c.json({"error": "conflicts with existing data"}, 409)
    raise err
```

Every exception and when it is raised is listed under [Database: Errors](database.md#errors). All of them but the programming mistakes are a `DbError`.

## Pitfalls

- **Database calls block.** Mark every handler that uses models with `@threaded`; see [Concurrency](concurrency.md).
- **`!=` skips `NULL`s.** `where(Book.published != d)` leaves out rows where `published` is `NULL`, as SQL does. Add `| Book.published.is_null()` to keep them.
- **Brackets around comparisons.** `Book.price < 10 | Book.price > 100` is not what it looks like: write `(Book.price < 10) | (Book.price > 100)`.
- **Conditions through to-many relations repeat rows.** `Author.where(Author.books.price > 1).all()` returns an author once per matching book. Add `.distinct()`. `count()` already counts each row once.
- **Paginate with `order()`.** Without it, row order is undefined.
- **`update()` and `delete()` with `limit()`** work on the rows the ordered query selects; without `order()` those rows are arbitrary.
- **`save()` of a row deleted elsewhere** updates nothing and raises nothing.
- **Strict types.** `bool` needs a real `bool` and `int` refuses `bool` and text: convert form values such as `"1"` and `"on"` first. `datetime` needs aware datetimes; `date` refuses a `datetime`.
- **`insert` runs one `INSERT` per row**, inside one transaction.
- **`upsert` needs a unique key** on its `conflict` columns. On MySQL it matches any unique key of the table.
- **`select()` gives dicts**, not instances: there is nothing to `save()`.
