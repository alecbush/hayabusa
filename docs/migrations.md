# Migrations

`hayabusa.migrations` changes a database's schema and data with numbered files: one file per change, each with an `up` list and a `down` list, applied in order of file name and recorded in that database's `hayabusa_migrations` table.

Three modules stack up, and each needs only the ones below it:

- `hayabusa.db`: the `Database`, a connection and raw SQL ([Raw SQL](orm.md#raw-sql)).
- `hayabusa.migrations`: the files and the runner. It needs no ORM: an app that writes only SQL uses it with `RunSQL`.
- `hayabusa.orm` (optional): models, and the schema operations that `hayabusa makemigrations` writes from them.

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
hayabusa makemigrations add_slug     # writes migrations/0002_add_slug.py from what changed in the models
hayabusa makemigrations --empty fix  # writes an empty migrations/0003_fix.py, for changes you write yourself
hayabusa migrate                     # applies every file not yet applied
hayabusa migrate down                # reverts the last applied file
hayabusa migrate down 0001           # reverts back to 0001 (0001 stays applied); "base" reverts all
hayabusa migrate up 0003             # applies up to and including 0003
hayabusa migrate --sql               # prints the statements, runs nothing
hayabusa migrate status              # lists applied, pending and unknown files
hayabusa migrate check               # exit 1 if models, files and database disagree: for CI
```

Run them in the project folder. They read every `Database` in `database.py` (`--module mod` reads `mod.py` instead) and import `models.py` when there is one, which binds the models. `makemigrations` without `--empty` needs bound models; everything else works without an ORM.

From Python: `migrations.upgrade(db)`, `migrations.downgrade(db)`, `migrations.status(db)` and `migrations.new(db.migrations, name)`. The database comes first; the files default to `db.migrations`, and a second argument gives another folder or a list of `Migration` objects. `upgrade` and `downgrade` take `dry_run=True` and `to=name`.

## Files from the models

`hayabusa makemigrations` compares the models with the schema that the files in the folder already build, and writes the next file. It needs no database. A generated file looks like this:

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
- A changed `unique` is applied only on SQLite, and a changed `__unique_together__` is not detected. Add or drop those with `orm.AddIndex(..., unique=True)`, `orm.DropIndex` or `migrations.RunSQL`.
- Changes made with `RunSQL` are invisible to it.
- A new `NOT NULL` column on an existing table needs a constant default; the generator refuses without one.

Reverting a dropped column or table brings back the structure, not the data.

From Python the generator is `orm.make_migration(db.models, name)`; it writes to the folder of the database the models are bound to, or to `path=`. `orm.migrate(db.models)` ([Creating tables](orm.md#creating-tables)) is enough while a project is young; once it has migration files, apply them with `migrations.upgrade(db)` instead.

## Files you write

Changes to data, and schema changes in an app without models, go in a file you write. `hayabusa makemigrations --empty statuses` writes an empty one to fill in:

```python
"""statuses"""
from hayabusa import migrations

up = [
    migrations.RunSQL("INSERT INTO statuses (code, name) VALUES ('open', 'Open'), ('closed', 'Closed'), ('legacy', 'Legacy')"),
]

down = [
    migrations.RunSQL("DELETE FROM statuses WHERE code IN ('open', 'closed', 'legacy')"),
]
```

Retiring a record that other rows point at is the same: move the references, then delete it.

```python
up = [
    migrations.RunSQL("UPDATE tickets SET status_id = :new WHERE status_id = :old", new="closed", old="legacy"),
    migrations.RunSQL("DELETE FROM statuses WHERE code = :old", old="legacy"),
]

down = None  # one-way: nothing records which tickets moved
```

If a reference is not moved, the database's foreign keys decide: `RESTRICT` and `NO ACTION` refuse the delete and the migration rolls back. With `CASCADE`, PostgreSQL, MySQL, SQL Server and Oracle delete the referencing rows. SQLite refuses, because migrations there check foreign keys at the end.

The same in Python, with the ORM. `migrations.RunPython(fn)` calls `fn(db)` inside the migration's transaction:

```python
from hayabusa import migrations
from models import Status, Ticket


def retire_legacy(db):
    Ticket.objects.using(db).filter(status_id="legacy").update(status_id="closed")
    Status.objects.using(db).filter(code="legacy").delete()


up = [migrations.RunPython(retire_legacy)]
down = None
```

Query through the `db` you are given. The models are imported as they are when the migration runs, so a migration that uses a column a later model drops stops working. Use `RunSQL` for a migration that has to keep running on new databases for years.

`RunSQL` takes named parameters as `db.execute()` does (see [Raw SQL](orm.md#raw-sql)). Give a per-database statement where the SQL differs: `migrations.RunSQL({"postgresql": "...", "*": "..."})`. A row with an explicit value in an auto-increment column works on SQLite and MySQL; PostgreSQL does not advance its sequence past it, and SQL Server refuses it. Give lookup tables a primary key you assign (a code, or `orm.Int(primary_key=True)`).

## Preconditions

A migration file can check the database before it runs, as Liquibase preconditions do:

```python
from hayabusa import migrations

pre = [
    migrations.SQLCheck("SELECT COUNT(*) FROM statuses WHERE code = 'closed'", 1),
]
on_fail = "halt"

up = [
    migrations.RunSQL("UPDATE tickets SET status_id = 'closed' WHERE status_id = 'legacy'"),
    migrations.RunSQL("DELETE FROM statuses WHERE code = 'legacy'"),
]
down = None
```

Every precondition must be true, or `on_fail` decides:

| `on_fail` | Effect |
|---|---|
| `"halt"` (default) | raise `migrations.PreconditionFailed`; this and later migrations do not run |
| `"skip"` | leave this migration pending and go on; it is checked again next time |
| `"mark_ran"` | record it as applied without running it (for a change the database already has) |

| Precondition | True when |
|---|---|
| `TableExists(table)` | the table exists |
| `ColumnExists(table, column)` | the column exists |
| `SQLCheck(sql, expect)` | the first value the query returns equals `expect` |
| `Not(precondition)` | the precondition is false |

Any function `fn(db)` that returns true or false also works. A table can be a name or a model. Preconditions are checked only when a migration is about to run, not by `--sql`. Downgrading a migration that was marked as applied only removes its record. `makemigrations` assumes every file's `up` ran, including skipped ones.

## Migrations in code

Migrations can also be a list in code. `down=`, `pre=` and `on_fail=` are optional; a migration without `down` cannot be reverted:

```python
from hayabusa import migrations, orm

MIGRATIONS = [
    migrations.Migration("0001_rename_title", orm.RenameColumn(Book, "name", "title"),
                         down=[orm.RenameColumn(Book, "title", "name")],
                         pre=[migrations.ColumnExists(Book, "name")], on_fail="mark_ran"),
    migrations.Migration("0002_price_to_decimal", orm.AlterColumn(Book, "price")),
    migrations.Migration("0003_backfill_slugs", migrations.RunSQL("UPDATE books SET slug = lower(title) WHERE slug IS NULL")),
    migrations.Migration("0004_drop_legacy", orm.DropColumn(Book, "legacy_code")),
]

migrations.upgrade(db, MIGRATIONS)
```

Applied names are recorded in the `hayabusa_migrations` table, so each migration runs once per database. Never edit or reorder a migration that has run somewhere; add a new one.

## Operations

`hayabusa.migrations` has the two that need no models:

| Operation | Effect |
|---|---|
| `RunSQL(sql, **params)` | your own statement, with named parameters; pass a dict keyed by database name for per-database SQL |
| `RunPython(fn)` | call `fn(db)`, for changes to data |

`hayabusa.orm` adds the schema operations:

| Operation | Effect |
|---|---|
| `CreateTables(*models)` | create missing tables and add missing columns, as `orm.migrate()` does |
| `RenameColumn(Model, old, new)` | rename, keeping the data |
| `AlterColumn(Model, field)` | change a column's type and nullability to match the model |
| `AddIndex(Model, *fields, unique=False)` | add an index |
| `DropIndex(Model, *columns, unique=False)` | drop an index made by `AddIndex` or `index=True` |
| `RenameTable(old, new)` | rename a table |
| `RebuildTable(Model)` | recreate the table from the model and copy the data |
| `DropColumn(Model, column)` | **destroys the column's data** |
| `DropTable(Model)` | **destroys the table and its data** |

Each ORM operation takes a model, a table frozen with `orm.table()`, or, where only the name matters, a table name.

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

- `hayabusa migrate --sql`, or `dry_run=True` on `migrations.upgrade()` and `migrations.downgrade()`, returns the SQL without running it.
- `hayabusa migrate check` reports model changes without a file, files not applied, unknown migrations, and columns that differ between the models and the database (`orm.diff(db.models)`).
- Back up the database before a migration that drops or alters anything.

Only one `upgrade` or `downgrade` runs at a time per database. On PostgreSQL, MySQL and SQL Server a database lock makes servers that migrate on start take turns: the first applies the files, the others wait (up to `migrations.LOCK_WAIT`, 600 seconds) and then find nothing to do. SQLite and Oracle have no such lock: run migrations from one place there (a release step, or one designated server).
