# Database and models: `hayabusa.db`

`hayabusa.db` is Hayabusa's ORM. It works with PostgreSQL, SQLite, MySQL/MariaDB, SQL Server and Oracle. It has two parts:

- **[Database](database.md)**: one database. It holds the connections and runs transactions, and it is a query builder over table names (`db.select(...).from_("books").join(...)`) that returns plain dicts. Raw SQL goes here too.
- **[Models](models.md)**: classes mapped to tables. The class carries the ORM functions (`Book.create()`, `Book.filter()`, `Book.get()`, `Book.upsert()`) and each instance is a row (`book.save()`, `book.delete()`).

Schema changes after the first release are [Migrations](migrations.md).

Import what you use from it, and keep the name `db` for your database:

```python
from hayabusa.db import Count, Database, Decimal, F, ForeignKey, migrate, Model, Text

db = Database("sqlite:///app.db")


class Author(Model):
    name = Text(max_length=100)
    email = Text(max_length=200, unique=True)


class Book(Model):
    title = Text(max_length=200)
    price = Decimal(10, 2, default=0)
    author = ForeignKey(Author, related_name="books")


db.bind([Author, Book])                      # these models read and write through db
migrate(db.models)                       # create missing tables; never drops anything

# models: rows as objects
ann = Author.create(name="Ann", email="ann@example.com")
Book.create(title="Go", price="12.50", author=ann)
ann = Author.upsert(on="email", email="ann@example.com", name="Ann B.")    # insert or update
cheap = Book.filter(price__lt=20, author__name__icontains="ann").order_by("title")
Book.filter(author=ann).update(price=F("price") * 2)

# the database: SQL over tables, rows as dicts
db.select("a.name", books=Count("*")).from_("books b") \
    .join("authors a", "a.id", "b.author_id").group_by("a.name").order_by("-books").all()
db.update("books").set(price=0).where(title="Go").execute()
db.query("SELECT title FROM books WHERE price < :max", max=20)

with db.transaction():                       # all of the above can share a transaction
    ...
```

| Task | Where |
|---|---|
| Connect, URLs and options | [Database: Connecting](database.md#connecting) |
| Joins, `GROUP BY`/`HAVING`, reports over tables | [Database: Query builder](database.md#query-builder) |
| Upsert a table row | [Database: Upsert](database.md#upsert) |
| Your own SQL | [Database: Raw SQL](database.md#raw-sql) |
| Transactions | [Database: Transactions](database.md#transactions) |
| Connection counts, threads, workers | [Database: Connections](database.md#connections-threads-and-processes) |
| Define models and fields | [Models: Defining models](models.md#defining-models), [Fields](models.md#fields) |
| Create, read, update, delete rows | [Models: CRUD](models.md#create-read-update-delete) |
| Insert-or-update a model | [Models: Upsert](models.md#upsert) |
| Filter, sort, slice, aggregate | [Models: Queries](models.md#queries), [Lookups](models.md#lookups), [Aggregates](models.md#aggregates) |
| Foreign keys and many-to-many | [Models: Relations](models.md#relations) |
| Errors | [Models](models.md#validation-and-errors), [Database](database.md#errors) |
| Renames, drops, type changes, data changes | [Migrations](migrations.md) |

Every value is sent as a bound parameter, and table and column names come from model definitions or are checked and quoted by the builder, so queries built through the ORM are not open to SQL injection.

The complete reference, with every argument and edge case, is [api-db.md](../hayabusa/skill/api-db.md).
