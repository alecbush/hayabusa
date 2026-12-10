# Migrations

`hayabusa.migrations` changes a database's schema and data with numbered files: one file per change, each with an `up(db)` function and a `down(db)` function, applied in order of file name and recorded in that database's `hayabusa_migrations` table.

Three modules stack up, and each needs only the ones below it:

- `hayabusa.db`: the `Database`, a connection and raw SQL ([Raw SQL](orm.md#raw-sql)).
- `hayabusa.migrations`: the files and the runner. It needs no ORM: a migration is plain Python that calls `db.execute()`.
- `hayabusa.orm` (optional): models. `hayabusa makemigrations` compares them with the database and writes the SQL for you.

## A database and its folder

Each `Database` names the folder of its migration files. `hayabusa new` puts the database in `database.py`:

```python
import os

from hayabusa.db import Database

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"),
              migrations=os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations"))
```

`migrations="migrations"` is the default. A relative folder is read from the working directory; the scaffold gives the folder next to `database.py`, so the app and the commands find it from anywhere.

The generated `app.py` applies the pending files when the server starts:

```python
from hayabusa import migrations
from database import db

if __name__ == "__main__":
    migrations.upgrade(db)
    app.listen()
```

## Commands

```
hayabusa makemigrations add_slug     # writes migrations/0002_add_slug.py: the SQL that brings the database up to the models
hayabusa makemigrations --empty fix  # writes an empty migrations/0003_fix.py, for changes you write yourself
hayabusa migrate                     # applies every file not yet applied
hayabusa migrate down                # reverts the last applied file
hayabusa migrate down 0001           # reverts back to 0001 (0001 stays applied); "base" reverts all
hayabusa migrate up 0003             # applies up to and including 0003
hayabusa migrate --dry-run           # lists the files it would apply, runs nothing
hayabusa migrate status              # lists applied, pending and unknown files
hayabusa migrate check               # exit 1 if models, files and database disagree: for CI
```

Run them in the project folder. They read every `Database` in `database.py` (`--module mod` reads `mod.py` instead) and import `models.py` when there is one, which binds the models. `makemigrations` without `--empty` needs bound models; everything else works without an ORM.

From Python: `migrations.upgrade(db)`, `migrations.downgrade(db)`, `migrations.status(db)` and `migrations.new(db.migrations, name)`. The database comes first; the files default to `db.migrations`, and a second argument gives another folder or a list of `Migration` objects. `upgrade` and `downgrade` take `to=name` and `dry_run=True`, which returns the names that would run.

## Files from the models

`hayabusa makemigrations` compares the models with the database and writes the next file: the SQL that closes the difference. It connects to the database, and the database must have every file applied, so run `hayabusa migrate` first. With files pending it stops with an error. A generated file looks like this:

```python
"""add_slug"""


def up(db):
    db.execute('ALTER TABLE "books" ADD COLUMN "slug" VARCHAR(200)')
    db.execute('CREATE INDEX "ix_books_slug" ON "books" ("slug")')


def down(db):
    db.execute('DROP INDEX IF EXISTS "ix_books_slug"')
    db.execute('ALTER TABLE "books" DROP COLUMN "slug"')
```

The file is plain SQL and does not import the models, so it keeps its meaning after the models change again. Read every generated file before you apply it, and edit it freely until it has run somewhere. After that, add a new file instead.

The SQL is written for the engine of the database it was compared with. Development and production must therefore run the same engine: a file written against SQLite is not meant for PostgreSQL. The `0001_initial.py` that `hayabusa new` writes is SQLite SQL; for another engine, delete it and run `hayabusa makemigrations`.

What `makemigrations` finds:

- new tables
- new columns and their indexes
- columns the models no longer have, written as `DROP COLUMN`

What it does not find. Write these yourself in a `makemigrations --empty` file:

- a rename (it shows up as a drop and an add; see below)
- a change of type, nullability or index
- a table whose model was deleted

A new `NOT NULL` column on an existing table needs a constant default or `null=True`; `makemigrations` refuses without one.

The database does not remember a dropped column's definition, so the `down` of a file that drops one starts with a line for you to replace:

```python
def down(db):
    raise NotImplementedError("add books.legacy_code back by hand: its definition is not known")
```

Replace it with the right `ALTER TABLE ... ADD COLUMN`, or delete `down` to make the file one-way. Reverting brings back the column, not its data.

A rename looks like a drop and an add, which loses the data:

```python
def up(db):
    db.execute('ALTER TABLE "books" ADD COLUMN "title" VARCHAR(200)')
    db.execute('ALTER TABLE "books" DROP COLUMN "name"')
```

Edit the file into a rename:

```python
def up(db):
    db.execute('ALTER TABLE "books" RENAME COLUMN "name" TO "title"')


def down(db):
    db.execute('ALTER TABLE "books" RENAME COLUMN "title" TO "name"')
```

An index is named after its column (`ix_books_name`). When the renamed column has one, drop it and create it under the new name in the same file.

From Python the generator is `orm.make_migration(db.models, name)`. It returns the new file's path, or `None` when the models and the database agree; `dry_run=True` returns the file's text and writes nothing. `orm.migrate(db.models)` ([Creating tables](orm.md#creating-tables)) is enough while a project is young; once it has migration files, apply them with `migrations.upgrade(db)` instead.

## Files you write

Changes to data, the changes `makemigrations` does not find, and every schema change in an app without models go in a file you write. `hayabusa makemigrations --empty statuses` writes one whose `up` and `down` raise `NotImplementedError` until you fill them in:

```python
"""statuses"""


def up(db):
    db.execute("INSERT INTO statuses (id, name) VALUES (:id, :name)", id=4, name="archived")


def down(db):
    db.execute("DELETE FROM statuses WHERE id = :id", id=4)
```

`up` and `down` get the `Database`. Call `db.execute()` and `db.query()` with named parameters ([Raw SQL](orm.md#raw-sql)); the file needs no import. A file must define `up`. A file without `down` cannot be reverted: `hayabusa migrate down` stops with an error before it runs anything.

Loops and checks are plain Python. Use `if` to skip a step the database already has, and `assert` or `raise` to stop the migration:

```python
from hayabusa import migrations


def up(db):
    if not migrations.table_columns(db, "statuses"):          # [] when the table does not exist
        db.execute("CREATE TABLE statuses (id INTEGER PRIMARY KEY, name VARCHAR(50) NOT NULL)")
    for id, name in [(1, "open"), (2, "closed")]:
        db.execute("INSERT INTO statuses (id, name) VALUES (:id, :name)", id=id, name=name)
    assert db.query_value("SELECT COUNT(*) FROM statuses") == 2, "statuses has other rows"
```

Where the SQL differs between engines, branch on `db.dialect.name` (`"postgresql"`, `"sqlite"`, `"mysql"`, `"mssql"`, `"oracle"`).

Retiring a record that other rows point at is the same: move the references, then delete it.

```python
def up(db):
    db.execute("UPDATE tickets SET status_id = :new WHERE status_id = :old", new=2, old=3)
    db.execute("DELETE FROM statuses WHERE id = :old", old=3)
    # no down: nothing records which tickets moved
```

If a reference is not moved, the database's foreign keys decide: `RESTRICT` and `NO ACTION` refuse the delete and the migration rolls back. With `CASCADE`, PostgreSQL, MySQL, SQL Server and Oracle delete the referencing rows. SQLite refuses, because migrations there check foreign keys at the end.

A migration can also import the models and query them through the `db` it is given (`Ticket.objects.using(db)`). The models are imported as they are when the migration runs, so a migration that uses a column a later model drops stops working. Use SQL for a migration that has to keep running on new databases for years.

A row with an explicit value in an auto-increment column works on SQLite and MySQL; PostgreSQL does not advance its sequence past it, and SQL Server refuses it. Give lookup tables a primary key you assign (a code, or `orm.Int(primary_key=True)`).

## Migrations in code

Migrations can also be a list in code: `migrations.Migration(name, up, down=None)` takes the same two functions.

```python
from hayabusa import migrations


def add_slug(db):
    db.execute("ALTER TABLE books ADD COLUMN slug VARCHAR(200)")


def drop_slug(db):
    db.execute("ALTER TABLE books DROP COLUMN slug")


def backfill_slugs(db):
    db.execute("UPDATE books SET slug = lower(title) WHERE slug IS NULL")


MIGRATIONS = [
    migrations.Migration("0001_add_slug", add_slug, down=drop_slug),
    migrations.Migration("0002_backfill_slugs", backfill_slugs),      # no down: cannot be reverted
]

migrations.upgrade(db, MIGRATIONS)
```

Applied names are recorded in the `hayabusa_migrations` table (`name` and `applied`, the time), so each migration runs once per database. Never edit or reorder a migration that has run somewhere; add a new one.

On PostgreSQL, SQLite and SQL Server each migration runs in one transaction, up or down: it applies fully or not at all. MySQL and Oracle commit schema changes immediately, so a failure there can leave a migration half applied.

## Several databases

An app can have several databases, each with its own folder and its own history:

```python
# database.py
import os

from hayabusa.db import Database

main = Database(os.environ["DATABASE_URL"], migrations="migrations/main")
events = Database(os.environ["EVENTS_URL"], migrations="migrations/events")
```

`hayabusa migrate`, `migrate status` and `migrate check` go through every database. `makemigrations` writes a file for each database that has bound models. `--db name` picks one, and is needed when there are several for `migrate down`, `migrate up rev` and `makemigrations --empty`. At start, call `migrations.upgrade()` for each.

## Environments and branches

Development, QA and production each have their own database, so each has its own history: the same files are applied to each when it is that environment's turn. `hayabusa migrate status` (`migrations.status(db)`) shows where one stands:

- **applied**: files in the folder that the database has applied
- **pending**: files not yet applied
- **unknown**: applied to the database, but not in the folder, for instance from another git branch

`upgrade` logs a warning about unknown migrations and leaves them alone; `hayabusa migrate check` fails on them. Revert them from the branch that has their files (`hayabusa migrate down`) before you switch, or keep them if that branch will be merged. For another branching strategy, build it on `status()`.

## Before you run migrations

- `hayabusa migrate --dry-run`, or `dry_run=True` on `migrations.upgrade()` and `migrations.downgrade()`, lists the migrations that would run and runs nothing. The SQL is in the files.
- `hayabusa migrate check` reports files not applied and unknown migrations. When no file is pending it also compares the models with the database, and prints the file `makemigrations` would write.
- Back up the database before a migration that drops or alters anything.

Only one `upgrade` or `downgrade` runs at a time per database. On PostgreSQL, MySQL and SQL Server a database lock makes servers that migrate on start take turns: the first applies the files, the others wait (up to `migrations.LOCK_WAIT`, 600 seconds) and then find nothing to do. SQLite and Oracle have no such lock: run migrations from one place there (a release step, or one designated server).
