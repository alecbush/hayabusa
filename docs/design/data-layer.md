# Design: the data layer

Status: proposed. Nothing on this page is built yet. The code on the branch today is the previous design:
`hayabusa.db` (raw SQL), `hayabusa.migrations` (SQL in `up(db)`/`down(db)`), `hayabusa.orm` (models and QuerySet).

## Layers

```
hayabusa.db          Database: connection, pool, transactions
                     Model and columns: the schema, one type mapping for every engine
                     query builder: select, insert, update, delete
                     db.sql(...): raw SQL, whole statements or fragments
hayabusa.migrations  up(db)/down(db) files, the runner, the history table
hayabusa.orm         (option B only) lookups, relations, save(), on top of the builder
```

Every app has a `Database`. Models, migrations and queries all go through it. Every query the builder writes runs
on SQLite, PostgreSQL, MySQL, SQL Server and Oracle. Raw SQL is the escape hatch, not the default.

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

A model is a table. Columns live in `hayabusa.db`.

```python
# models.py
from hayabusa.db import Model, AutoField, Text, Int, Bool, DateTime, ForeignKey

from database import db


class Author(Model):
    name = Text(max_length=100)
    mentor_id = ForeignKey("Author", null=True, on_delete="SET NULL")


class Book(Model):
    __table__ = "books"                         # default: the class name in snake case, plural
    title = Text(max_length=200)
    pages = Int(null=True)
    published = Bool(default=False)
    author_id = ForeignKey(Author, on_delete="CASCADE")
    created = DateTime(default=db.now)
    __unique__ = [("author_id", "title")]


db.bind([Author, Book])
```

Column options: `null`, `unique`, `index`, `primary_key`, `default` (a constant or a function), `max_length`.
Every model gets `id = AutoField()` unless it declares a primary key.

A model is a plain value class: `Book(title="Go", author_id=1)` builds an instance, and `book.title` reads a column.
Rows come back from the database as instances.

## Select

```python
from hayabusa.db import func

books = (db.select(Book)
           .where(Book.title.like("Go%"), Book.pages > 100)          # several conditions: AND
           .order_by(Book.created.desc())
           .limit(10)
           .all())                                                   # -> [Book]

book = db.select(Book).where(Book.id == 3).one()                     # -> Book or None
n = db.select(func.count()).from_(Book).where(Book.pages.is_(None)).value()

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

Conditions use `&`, `|` and `~`, not `and`, `or` and `not`, which Python cannot overload:

```python
db.select(Book).where((Book.pages < 50) | Book.pages.is_(None)).all()
db.select(Book).where(~Book.published & (Book.author_id == 1)).all()
```

An expression refuses `bool()`, so `if Book.id == 3:` raises a TypeError instead of being silently true.

Self-joins, subqueries, CTEs and window functions:

```python
mentor = Author.alias("mentor")
(db.select(Author.name, mentor.name.label("mentor"))
   .left_join(mentor, Author.mentor_id == mentor.id)
   .all())

busy = db.select(Book.author_id).where(Book.pages > 500)
db.select(Author).where(Author.id.in_(busy)).all()
db.select(Author).where(db.exists(Book).where(Book.author_id == Author.id)).all()

ranked = (db.select(Book.title, Book.author_id,
                    func.row_number().over(partition_by=Book.author_id, order_by=Book.pages.desc()).label("rank"))
            .cte("ranked"))
db.select(ranked).where(ranked.c.rank <= 3).all()
```

Loading related rows without N+1, in two queries:

```python
books = db.select(Book).where(Book.published).all()
db.load(books, Book.author_id)              # sets book.author on each, one query for every author
```

## Insert

```python
book_id = db.insert(Book).values(title="Go", author_id=1).returning(Book.id).value()

db.insert(Book).values([
    {"title": "Go", "author_id": 1},
    {"title": "Rust", "author_id": 2},
]).run()                                                   # -> 2, one statement

book = db.insert(Book(title="Go", author_id=1)).one()      # -> the instance, with id and defaults

db.insert(Archive).from_(db.select(Book.id, Book.title).where(Book.created < cutoff)).run()

db.insert(Book).values(id=3, title="Go 2").on_conflict(Book.id).update(title="Go 2").run()
db.insert(Tag).values(name="go").on_conflict(Tag.name).ignore().run()
```

`.returning()`: native on PostgreSQL, SQLite and SQL Server. On MySQL a single-row insert gets the id from the
driver; a bulk insert with `.returning()` raises. Upsert: `ON CONFLICT` on PostgreSQL and SQLite, `ON DUPLICATE
KEY` on MySQL, `MERGE` on SQL Server and Oracle.

## Update

```python
db.update(Book).set(title="Go 2").where(Book.id == 3).run()                  # -> rows changed
db.update(Book).set(pages=Book.pages + 1).where(Book.author_id == 1).run()   # computed in SQL

book.title = "Go 2"
db.update(book).run()                                     # every column, by primary key
db.update(book, Book.title).run()                         # only the columns named
```

## Delete

```python
db.delete(Book).where(Book.id == 3).run()                 # -> rows deleted
db.delete(Book).where(Book.author_id.in_(db.select(Author.id).where(Author.name == "Ann"))).run()
db.delete(book).run()                                     # by primary key

db.delete(Book).run()                                     # no where: raises
db.delete(Book).where(True).run()                         # every row, on purpose
```

`update` without `where` is refused the same way.

## Raw SQL

One entry, ending in the same verbs as the builder. It replaces `query`, `query_one`, `query_value`, `execute` and
`execute_raw`.

```python
db.sql("SELECT * FROM books WHERE pages > :p", p=100).all()            # -> [dict]
db.sql("SELECT * FROM books WHERE id = :id", id=3).one()               # -> dict or None
db.sql("SELECT COUNT(*) FROM books").value()                           # -> value
db.sql("UPDATE books SET pages = :p WHERE id = :id", p=1, id=3).run()  # -> rows changed
db.sql("WITH RECURSIVE ...", x=1).all(Book)                            # -> [Book]
```

The same `sql()` is a fragment inside a builder query:

```python
from hayabusa.db import sql

db.select(Book).where(sql("tsv @@ plainto_tsquery(:q)", q=term), Book.pages > 100).all()
```

`:name` parameters are always bound, never pasted into the SQL. A list becomes `IN (...)`; a model instance becomes
its primary key.

## Verbs

Every statement, built or written, ends in one of:

| Verb | Returns |
|---|---|
| `.all()` | a list of model instances (`select(Model)`) or dicts |
| `.one()` | one row or None; raises if there are several |
| `.value()` | the first column of the one row, or None |
| `.run()` | the number of rows changed |

Nothing runs until a verb is called.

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
meaning when the model changes. Data changes use the builder or `db.sql`:

```python
def up(db):
    db.sql("UPDATE books SET slug = LOWER(title)").run()
    if db.dialect.name == "postgresql":                    # engine-specific: say so with an if
        db.sql("CREATE INDEX ix_books_tsv ON books USING gin (to_tsvector('english', title))").run()
```

```
hayabusa makemigrations [name]        compare the models with the database, write the next file
hayabusa makemigrations --empty name  an empty file to fill in
hayabusa migrate [up [rev]] [--dry-run]
hayabusa migrate down [rev] [--dry-run]
hayabusa migrate status
hayabusa migrate check
```

`makemigrations` compares the bound models with the live database (every file applied) and writes helper calls. It
finds new tables, new and dropped columns, and changes of type, nullability and index. A rename shows up as a drop
and an add: edit it into `rename_column`. Each `Database` has its own folder; unknown migrations (from another branch)
are reported and left alone.

## Open: A or B

**A. Builder only.** Everything above, and no `hayabusa.orm`.

**B. Builder plus ORM.** The same models gain relations and the familiar ORM calls. Every ORM query compiles
through the builder, so there is one compiler.

```python
from hayabusa import orm


class Author(orm.Model):
    name = orm.Text(max_length=100)


class Book(orm.Model):
    title = orm.Text(max_length=200)
    author = orm.ForeignKey(Author, related_name="books", on_delete="CASCADE")   # column author_id
    tags = orm.ManyToMany("Tag", related_name="books")


Book.objects.filter(author__publisher__country="JP", pages__gt=100).order_by("-created")[:10]
Author.objects.annotate(n=orm.Count("books")).filter(n__gt=2)
Book.objects.select_related("author").prefetch_related("tags")

book = Book.objects.create(title="Go", author=ann)
book.author.name                       # lazy: one query on first access
ann.books.all()
book.title = "Go 2"; book.save()
book.delete()

Book.objects.filter(author__name="Ann").where(Book.pages > Book.title.length())   # builder expressions mix in
```

When a query outgrows lookups, it moves to `db.select(...)` on the same models.

| Need | A | B |
|---|---|---|
| filter along foreign keys | explicit join | `author__name="Ann"` |
| related rows | `db.load(...)` | `book.author`, prefetch |
| write one row | `db.insert(...)`, `db.update(book)` | `book.save()` |
| hidden queries | none | lazy relations |
| non-FK joins, CTEs, window functions | builder | builder |

## Other open questions

- `hayabusa.schema` validates requests and responses, not the database. With `Model` and columns in `db`, the name
  now misleads more. Proposed: rename the module to `hayabusa.validation` and keep the class `Schema`.
- With B: does `orm.Model` subclass `db.Model`, or is there one `Model` with relations added by `orm`?

## Build order

Each step is tested on every engine and pushed before the next.

1. `Model`, columns, `Table` and DDL in `db`; the per-engine type and DDL code moves down from `orm`.
2. Expressions and `select`: joins, grouping, aggregates, subqueries, CTEs.
3. `insert`, `update`, `delete`: returning, upsert, bulk.
4. `db.sql`; the five raw functions go.
5. Migrations: schema helpers, `makemigrations` writing helper calls.
6. A: remove `orm`. B: move `orm` onto the builder.
7. Scaffold, examples, docs and the skill reference.

## Before calling it stable

- Built and tested on SQLite, PostgreSQL, MySQL, SQL Server and Oracle in CI.
- One real app built on it.
- The API frozen; changes after that go through deprecation.
