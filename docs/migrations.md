# Migrations

[`orm.migrate()`](models.md#creating-tables) adds tables and columns, and is enough while a project is young. For everything else there are migration files: one file per change, each with an `up` list and a `down` list, applied in order of file name and recorded in the `orm_migrations` table.

## Migration files

`hayabusa makemigrations` compares the models with the schema that the files in `migrations/` already build, and writes the next file. It needs no database.

```
hayabusa makemigrations add_slug     # writes migrations/0002_add_slug.py
hayabusa makemigrations --empty fix  # writes an empty migrations/0003_fix.py, for changes you write yourself
hayabusa migrate                     # applies every file not yet applied
hayabusa migrate down                # reverts the last applied file
hayabusa migrate down 0001           # reverts back to 0001 (0001 stays applied); "base" reverts all
hayabusa migrate up 0003             # applies up to and including 0003
hayabusa migrate --sql               # prints the statements, runs nothing
hayabusa migrate check               # exit 1 if models, files and database disagree: for CI
```

The commands expect the layout `hayabusa new` creates: `models.py` defines `db = orm.Database(url)` and binds the models with `db.bind([...])`. A generated file looks like this:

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
- A changed `unique` is applied only on SQLite, and a changed `__unique_together__` is not detected. Add or drop those with `AddIndex(..., unique=True)`, `DropIndex` or `RunSQL`.
- Changes made with `RunSQL` are invisible to it.
- A new `NOT NULL` column on an existing table needs a constant default; the generator refuses without one.

Reverting a dropped column or table brings back the structure, not the data.

From Python, the same functions are `orm.make_migration(db.models, name)`, `orm.upgrade("migrations", db)` and `orm.downgrade("migrations", db)`. Once a project has migration files, call `orm.upgrade("migrations", db)` where it called `orm.migrate(db.models)`, or run `hayabusa migrate` as a release step.

Only one `upgrade` or `downgrade` runs at a time per database. On PostgreSQL, MySQL and SQL Server a database lock makes servers that migrate on start take turns: the first applies the files, the others wait (up to `orm.MIGRATION_LOCK_WAIT`, 600 seconds) and then find nothing to do. SQLite and Oracle have no such lock: run migrations from one place there.

## Data migrations

Changes to data go in a file of their own, as SQL or as Python. `hayabusa makemigrations --empty statuses` writes an empty one to fill in:

```python
"""statuses"""
from hayabusa import orm

up = [
    orm.RunSQL("INSERT INTO statuses (code, name) VALUES ('open', 'Open'), ('closed', 'Closed'), ('legacy', 'Legacy')"),
]

down = [
    orm.RunSQL("DELETE FROM statuses WHERE code IN ('open', 'closed', 'legacy')"),
]
```

Retiring a record that other rows point at is the same: move the references, then delete it.

```python
up = [
    orm.RunSQL("UPDATE tickets SET status_id = :new WHERE status_id = :old", new="closed", old="legacy"),
    orm.RunSQL("DELETE FROM statuses WHERE code = :old", old="legacy"),
]

down = None  # one-way: nothing records which tickets moved
```

If a reference is not moved, the database's foreign keys decide: `RESTRICT` and `NO ACTION` refuse the delete and the migration rolls back. With `CASCADE`, PostgreSQL, MySQL, SQL Server and Oracle delete the referencing rows. SQLite refuses, because migrations there check foreign keys at the end.

The same in Python, with the ORM. `orm.RunPython(fn)` calls `fn(db)` inside the migration's transaction:

```python
from hayabusa import orm
from models import Status, Ticket


def retire_legacy(db):
    Ticket.using(db).filter(status_id="legacy").update(status_id="closed")
    Status.using(db).filter(code="legacy").delete()


up = [orm.RunPython(retire_legacy)]
down = None
```

Query through the `db` you are given. The models are imported as they are when the migration runs, so a migration that uses a column a later model drops stops working. Use `RunSQL` for a migration that has to keep running on new databases for years.

`RunSQL` takes named parameters as `db.execute()` does (see [Raw SQL](database.md#raw-sql)). Give a per-database statement where the SQL differs: `orm.RunSQL({"postgresql": "...", "*": "..."})`. A row with an explicit value in an auto-increment column works on SQLite and MySQL; PostgreSQL does not advance its sequence past it, and SQL Server refuses it. Give lookup tables a primary key you assign (a code, or `orm.Int(primary_key=True)`).

## Preconditions

A migration file can check the database before it runs, as Liquibase preconditions do:

```python
from hayabusa import orm

pre = [
    orm.SQLCheck("SELECT COUNT(*) FROM statuses WHERE code = 'closed'", 1),
]
on_fail = "halt"

up = [
    orm.RunSQL("UPDATE tickets SET status_id = 'closed' WHERE status_id = 'legacy'"),
    orm.RunSQL("DELETE FROM statuses WHERE code = 'legacy'"),
]
down = None
```

Every precondition must be true, or `on_fail` decides:

| `on_fail` | Effect |
|---|---|
| `"halt"` (default) | raise `orm.PreconditionFailed`; this and later migrations do not run |
| `"skip"` | leave this migration pending and go on; it is checked again next time |
| `"mark_ran"` | record it as applied without running it (for a change the database already has) |

| Precondition | True when |
|---|---|
| `TableExists(table)` | the table exists |
| `ColumnExists(table, column)` | the column exists |
| `SQLCheck(sql, expect)` | the first value the query returns equals `expect` |
| `Not(precondition)` | the precondition is false |

Any function `fn(db)` that returns true or false also works. Preconditions are checked only when a migration is about to run, not by `--sql`. Downgrading a migration that was marked as applied only removes its record. `makemigrations` assumes every file's `up` ran, including skipped ones.

## Migrations in code

Migrations can also be a list in code. `down=`, `pre=` and `on_fail=` are optional; a migration without `down` cannot be reverted:

```python
MIGRATIONS = [
    orm.Migration("0001_rename_title", orm.RenameColumn(Book, "name", "title"),
                  down=[orm.RenameColumn(Book, "title", "name")],
                  pre=[orm.ColumnExists(Book, "name")], on_fail="mark_ran"),
    orm.Migration("0002_price_to_decimal", orm.AlterColumn(Book, "price")),
    orm.Migration("0003_backfill_slugs", orm.RunSQL("UPDATE books SET slug = lower(title) WHERE slug IS NULL")),
    orm.Migration("0004_drop_legacy", orm.DropColumn(Book, "legacy_code")),
]

orm.migrate(db.models)
orm.upgrade(MIGRATIONS, db)      # orm.apply_migrations is the same function
```

Applied names are recorded in the `orm_migrations` table, so each migration runs once per database. Never edit or reorder a migration that has run somewhere; add a new one.

## Operations

| Operation | Effect |
|---|---|
| `CreateTables(*models)` | create missing tables and add missing columns, as `migrate()` does |
| `RenameColumn(Model, old, new)` | rename, keeping the data |
| `AlterColumn(Model, field)` | change a column's type and nullability to match the model |
| `AddIndex(Model, *fields, unique=False)` | add an index |
| `DropIndex(Model, *columns, unique=False)` | drop an index made by `AddIndex` or `index=True` |
| `RenameTable(old, new)` | rename a table |
| `RunSQL(sql, **params)` | your own statement, with named parameters; pass a dict keyed by database name for per-database SQL |
| `RunPython(fn)` | call `fn(db)`, for changes to data written with the ORM |
| `RebuildTable(Model)` | recreate the table from the model and copy the data |
| `DropColumn(Model, column)` | **destroys the column's data** |
| `DropTable(Model)` | **destroys the table and its data** |

Each operation takes a model, a table frozen with `orm.table()`, or, where only the name matters, a table name.

On PostgreSQL, SQLite and SQL Server each migration runs in one transaction, up or down: it applies fully or not at all. MySQL and Oracle commit schema changes immediately, so a failure there can leave a migration half applied.

Before you run migrations:

- `hayabusa migrate --sql`, or `dry_run=True` on `orm.upgrade()` and `orm.downgrade()`, returns the SQL without running it.
- `hayabusa migrate check` reports model changes without a file, files not applied, and columns that differ between the models and the database (`orm.diff(db.models)`).
- Back up the database before a migration that drops or alters anything.

When several servers start at once, run migrations from one place (a release step, or one designated server), not from every server.
