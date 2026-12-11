# Database and models: `hayabusa.db`

`hayabusa.db` is Hayabusa's database library. It works with PostgreSQL, SQLite, MySQL/MariaDB, SQL Server and Oracle. It has two parts:

- **[Database](database.md)**: one database. It holds the connections, runs transactions and native SQL (`db.sql(...)`), and queries tables by name (`db.table("books")`), returning plain dicts.
- **[Models](models.md)**: classes mapped to tables, with columns declared by annotation. The class starts queries (`Book.where(...)`, `Book.get(...)`, `Book.create(...)`) and each instance is a row (`book.save()`, `book.delete()`).

Both give the same `Query`: one set of methods to learn. Schema changes after the first release are [Migrations](migrations.md).

```python
from decimal import Decimal

from hayabusa.db import Database, Model, col, fn, migrate, ref

db = Database("sqlite:///app.db")


class Author(Model):
    name: str = col(max_length=100)
    email: str = col(max_length=200, unique=True)


class Book(Model):
    title: str = col(max_length=200)
    price: Decimal = col(digits=10, places=2, default=0)
    author: Author = ref(backref="books")


db.bind(Author, Book)                    # these models read and write through db
migrate(db.models)                       # create missing tables; never drops anything

# models: rows as objects
ann = Author.create(name="Ann", email="ann@example.com")
Book.create(title="Go", price="12.50", author=ann)
ann = Author.upsert({"email": "ann@example.com", "name": "Ann B."}, conflict=[Author.email])    # insert or update
cheap = Book.where(Book.price < 20, Book.author.name.icontains("ann")).order(Book.title).all()
Book.where(author=ann).update(price=Book.price * 2)

# tables by name: the same query, rows as dicts
db.table("books b").join("authors a", on="a.id = b.author_id") \
    .select("a.name", books=fn.count()).order("-books").all()
db.table("books").where(title="Go").update(price=0)

# native SQL
db.sql("SELECT title FROM books WHERE price < :max", max=20).all()

with db.transaction():                   # all of the above can share a transaction
    ...
```

| Task | Where |
|---|---|
| Connect, URLs and options | [Database: Connecting](database.md#connecting) |
| Joins and reports over tables by name | [Database: Queries on tables](database.md#queries-on-tables) |
| Upsert a table row | [Database: Upsert](database.md#upsert) |
| Your own SQL | [Database: Native SQL](database.md#native-sql) |
| Transactions | [Database: Transactions](database.md#transactions) |
| Connection counts, threads, workers | [Database: Connections](database.md#connections-threads-and-processes) |
| Define models and fields | [Models: Defining models](models.md#defining-models), [Fields](models.md#fields) |
| Create, read, update, delete rows | [Models: CRUD](models.md#create-read-update-delete) |
| Insert-or-update a model | [Models: Upsert](models.md#upsert) |
| Filter, sort, limit | [Models: Queries](models.md#queries), [Conditions](models.md#conditions) |
| Pick columns, count, sum, group | [Models: Selecting columns and aggregates](models.md#selecting-columns-and-aggregates) |
| References and many-to-many | [Models: Relations](models.md#relations) |
| Errors | [Database: Errors](database.md#errors) |
| Renames, drops, type changes, data changes | [Migrations](migrations.md) |

Three rules hold everywhere:

- **Nothing runs by accident.** A query runs when you ask for rows or write. Using one as a truth value, an update without a condition, and reading a relation that was not loaded are errors, not silent queries.
- **No injection.** Every value is sent as a bound parameter. Table and column names come from model definitions, or are checked and quoted.
- **One error tree.** Every database failure is a `DbError`.

The complete reference, with every argument and edge case, is [api-db.md](../hayabusa/skill/api-db.md).
