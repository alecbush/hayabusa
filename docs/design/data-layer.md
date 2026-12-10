# Design: the data layer

Status: decided, being built. Build order at the end says what exists so far.

## One package

Everything about the database lives in `hayabusa.db`: the connection, models, both query styles and raw SQL. There is
no separate ORM module.

```python
from hayabusa.db import Database, Model, Text, Int, ForeignKey, func, sql
```

Inside, it is split into files:

```
hayabusa/db/
    __init__.py       the public names
    engine.py         Database: connection, pool, transactions, db.sql
    dialects.py       per-engine SQL: types, quoting, DDL, LIMIT, value conversion, upsert
    columns.py        Text, Int, ForeignKey, ManyToMany, ...
    model.py          Model, db.Model, relations, save(), objects (lookups)
    query.py          expressions; select, insert, update, delete
    schema.py         DDL: create_table, add_column, ... and the model/database diff
hayabusa/migrations.py   files, runner, history table
```

Every query, built or looked up, compiles through one compiler and runs on SQLite, PostgreSQL, MySQL, SQL Server
and Oracle. Raw SQL is the escape hatch, not the default.

## Decisions

| Decision | Choice |
|---|---|
| Where models and queries live | one package, `hayabusa.db` |
| Query styles | both: lookups (`Book.objects.filter(...)`) and the builder (`db.select(...)`); lookups compile through the builder |
| Binding models | `class Book(db.Model)`; a plain `Model` plus `db.bind([...])` for shared models |
| Foreign keys | Django style: field `author`, column `author_id` |
| Typing | columns are generic descriptors: `Book.title` is a column on the class, a `str` on an instance |
| Raw SQL | one entry, `db.sql(...)`, ending in the builder's verbs |
| Migrations | `up(db)`/`down(db)` files; portable schema helpers; one folder per database |
| Sync or async | sync only; async would be a separate API |
| Read replicas | not now; `using(db)` on every query covers a second database |

## Database

```python
# database.py
import os

from hayabusa.db import Database

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"),
              migrations=os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations"))
```

```python
with db.transaction():          # nested blocks become savepoints
    ...
```

## Models

`db.Model` is a base class bound to that database: a model that subclasses it needs no `bind` call.

```python
# models.py
from hayabusa.db import Text, Int, Bool, DateTime, ForeignKey, ManyToMany

from database import db


class Author(db.Model):
    name = Text(max_length=100)
    mentor = ForeignKey("Author", null=True, related_name="mentees", on_delete="SET NULL")


class Book(db.Model):
    __table__ = "books"                         # default: the class name in snake case, plural
    __unique_together__ = [("author", "title")]
    title = Text(max_length=200)
    pages = Int(null=True)
    published = Bool(default=False)
    author = ForeignKey(Author, related_name="books", on_delete="CASCADE")   # column author_id
    tags = ManyToMany("Tag", related_name="books")
    created = DateTime(auto_now_add=True)
```

Several databases: each model names its own, `class Event(events_db.Model)`.

A model shared by several databases subclasses the plain `Model` and is bound by hand:

```python
from hayabusa.db import Model

class Setting(Model):
    key = Text(max_length=50, primary_key=True)

db.bind([Setting])
```

Column options: `null`, `unique`, `index`, `primary_key`, `default` (a constant or a function), `column` (the column
name), plus each type's own (`max_length`, `max_digits`/`places`, `tz`, `auto_now`, `auto_now_add`). Every model gets
`id = AutoField()` unless it declares a primary key.

### Types

Columns are generic descriptors. On the class they are columns, for queries; on an instance they are values:

```python
Book.title          # Text[str]: a column, Book.title == "Go" is an expression
book.title          # str
book.pages          # int | None        (null=True)
book.author         # Author            (loaded on first access)
book.author_id      # int
```

Editors and type checkers see the same.

## Lookups

```python
Book.objects.filter(title__startswith="Go", pages__gt=100).order_by("-created")[:10]
Book.objects.filter(author__name__in=["Ann", "Bo"])                     # the join is written for you
Book.objects.filter(Q(pages__isnull=True) | Q(pages__lt=50)).count()
Author.objects.annotate(n=Count("books")).filter(n__gt=2)
Book.objects.select_related("author").prefetch_related("tags")

book = Book.objects.create(title="Go", author=ann)
book.author.name                       # one query on first access
ann.books.all()
book.title = "Go 2"; book.save()
book.tags.add(go)
book.delete()
Book.objects.filter(author=ann).update(pages=F("pages") + 1)
```

## Builder

```python
from hayabusa.db import func

books = (db.select(Book)
           .where(Book.title.like("Go%"), Book.pages > 100)          # several conditions: AND
           .order_by(Book.created.desc())
           .limit(10)
           .all())                                                   # -> [Book]

rows = (db.select(Book.title, Author.name.label("author"))
          .join(Author, Book.author_id == Author.id)
          .where(Author.name.in_(["Ann", "Bo"]))
          .all())                                                    # -> [{"title": ..., "author": ...}]

(db.select(Author.name, func.count(Book.id).label("books"))
   .left_join(Book, Book.author_id == Author.id)
   .group_by(Author.id)
   .having(func.count(Book.id) > 2)
   .all())
```

Conditions use `&`, `|` and `~`; Python cannot overload `and`, `or` and `not`. An expression refuses `bool()`, so
`if Book.id == 3:` raises a TypeError instead of being silently true.

```python
db.select(Book).where((Book.pages < 50) | Book.pages.is_(None)).all()
```

Self-joins, subqueries, CTEs and window functions:

```python
mentor = Author.alias("mentor")
db.select(Author.name, mentor.name.label("mentor")).left_join(mentor, Author.mentor_id == mentor.id).all()

busy = db.select(Book.author_id).where(Book.pages > 500)
db.select(Author).where(Author.id.in_(busy)).all()
db.select(Author).where(db.exists(Book).where(Book.author_id == Author.id)).all()

ranked = (db.select(Book.title, Book.author_id,
                    func.row_number().over(partition_by=Book.author_id, order_by=Book.pages.desc()).label("rank"))
            .cte("ranked"))
db.select(ranked).where(ranked.c.rank <= 3).all()
```

The two styles mix: `Book.objects.filter(author__name="Ann").where(Book.pages > Book.title.length())`.

### Insert, update, delete

```python
book_id = db.insert(Book).values(title="Go", author_id=1).returning(Book.id).value()
db.insert(Book).values([{"title": "Go", "author_id": 1}, {"title": "Rust", "author_id": 2}]).run()
db.insert(Archive).from_(db.select(Book.id, Book.title).where(Book.created < cutoff)).run()
db.insert(Book).values(id=3, title="Go 2").on_conflict(Book.id).update(title="Go 2").run()
db.insert(Tag).values(name="go").on_conflict(Tag.name).ignore().run()

db.update(Book).set(pages=Book.pages + 1).where(Book.author_id == 1).run()
db.delete(Book).where(Book.created < cutoff).run()

db.delete(Book).run()                    # no where: raises (update too)
db.delete(Book).where(True).run()        # every row, on purpose
```

`.returning()`: native on PostgreSQL, SQLite and SQL Server. On MySQL a single-row insert gets the id from the
driver; a bulk insert with `.returning()` raises. Upsert: `ON CONFLICT` on PostgreSQL and SQLite, `ON DUPLICATE
KEY` on MySQL, `MERGE` on SQL Server and Oracle.

## Raw SQL

One entry, ending in the same verbs. It replaces `query`, `query_one`, `query_value`, `execute` and `execute_raw`.

```python
db.sql("SELECT * FROM books WHERE pages > :p", p=100).all()            # -> [dict]
db.sql("SELECT * FROM books WHERE id = :id", id=3).one()               # -> dict or None
db.sql("SELECT COUNT(*) FROM books").value()                           # -> value
db.sql("UPDATE books SET pages = :p WHERE id = :id", p=1, id=3).run()  # -> rows changed
db.sql("WITH RECURSIVE ...", x=1).all(Book)                            # -> [Book]

db.select(Book).where(sql("tsv @@ plainto_tsquery(:q)", q=term)).all()   # a fragment in a builder query
```

`:name` parameters are always bound, never pasted into the SQL. A list becomes `IN (...)`; a model instance becomes
its primary key.

## Verbs

| Verb | Returns |
|---|---|
| `.all()` | a list of model instances (`select(Model)`) or dicts |
| `.one()` | one row or None; raises if there are several |
| `.value()` | the first column of the one row, or None |
| `.run()` | the number of rows changed |

Nothing runs until a verb is called. A lookup QuerySet runs when it is iterated, as now.

## Migrations

Files are `up(db)` and `down(db)`. Schema changes use portable helpers that write the SQL for the database that runs
them, so one file runs on every engine.

```python
"""add_slug"""
from hayabusa.db import Text


def up(db):
    db.add_column("books", "slug", Text(max_length=200, null=True), index=True)


def down(db):
    db.drop_column("books", "slug")
```

Helpers: `create_table`, `drop_table`, `rename_table`, `add_column`, `drop_column`, `rename_column`,
`alter_column`, `add_index`, `drop_index`. A column definition is written into the file, so the file keeps its
meaning when the model changes. Data changes use the builder or `db.sql`; engine-specific SQL goes under
`if db.dialect.name == "postgresql":`.

`makemigrations` compares the bound models with the live database (every file applied) and writes helper calls. It
finds new tables, new and dropped columns, and changes of type, nullability and index. A rename shows up as a drop
and an add: edit it into `rename_column`.

## Open

- `class Book(db.Model)` works, but mypy and pyright reject a property as a base class ("Name db.Model is not
  defined", "Argument to class must be a base class"). Column types on instances still come through. The
  type-checker-clean alternative is a class keyword, `class Book(Model, db=db)`. Decide before the scaffold and docs
  move to `hayabusa.db` in step 7.
- `hayabusa.schema` validates requests and responses, not the database. Proposed: rename the module to
  `hayabusa.validation` and keep the class `Schema`.

## Build order

Each step keeps every test passing and is pushed before the next.

1. **Done.** The `hayabusa.db` package; one dialect class per engine (types, DDL and value conversion moved down from
   the ORM); columns as typed descriptors (`Book.author_id` is a column too); `Model`, `db.Model`, relations and
   lookups moved into `db`; table introspection (`table_columns`) moved from `migrations` to `db.schema`.
   `hayabusa.orm` re-exports everything until step 7, so existing code keeps working.
2. Expressions and `select`: column operators, joins, grouping, aggregates, subqueries, CTEs, window functions.
3. `insert`, `update`, `delete`: returning, upsert, bulk.
4. `db.sql`; the five raw functions go.
5. Lookups compile through the builder; the ORM's own compiler goes.
6. Migrations: schema helpers on `db`, `makemigrations` writing helper calls, type/nullability/index detection.
7. `hayabusa.orm` goes; scaffold, examples, docs and the skill reference move to `hayabusa.db`.

## Before calling it stable

- Built and tested on SQLite, PostgreSQL, MySQL, SQL Server and Oracle in CI.
- One real app built on it.
- The API frozen; changes after that go through deprecation.
