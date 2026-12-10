"""migrations: numbered files of schema changes, applied once per database and recorded in it. Needs no models.

    from hayabusa import migrations
    db = Database(url, migrations="migrations")         # each database has its own folder (default "migrations")
    migrations.new(db.migrations, "add_status")         # writes migrations/0001_add_status.py to fill in:

        def up(db):
            db.execute("ALTER TABLE tickets ADD status VARCHAR(20)")

        def down(db):
            db.execute("ALTER TABLE tickets DROP COLUMN status")

    migrations.upgrade(db)                              # apply every file not yet applied, in order of file name
    migrations.downgrade(db)                            # revert the last one applied
    migrations.status(db)                               # -> {"applied": [...], "pending": [...], "unknown": [...]}

A file defines up(db) and, to be revertible, down(db): plain functions that get the database. Each database
records what it applied in its hayabusa_migrations table.
hayabusa.orm writes these files from the models (orm.make_migration); the files themselves do not use it.
"""
import contextlib
import datetime as _dt
import logging
import os
import re
import runpy
import time

from . import db as _db
from .db import DatabaseError, IntegrityError

__all__ = ["Migration", "upgrade", "downgrade", "status", "new", "table_columns"]

_log = logging.getLogger("hayabusa")
HISTORY = "hayabusa_migrations"
LOCK_WAIT = 600.0  # seconds upgrade()/downgrade() wait for another server's migration run to end


# per database (by db.dialect.name)
_COLUMNS = {  # one row per column name of table :t in the current schema
    "postgresql": "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
                  "AND table_name = :t",
    "sqlite": "SELECT name FROM pragma_table_info(:t)",
    "mysql": "SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = :t",
    "mssql": "SELECT column_name FROM information_schema.columns WHERE table_schema = SCHEMA_NAME() AND table_name = :t",
    "oracle": "SELECT column_name FROM user_tab_columns WHERE table_name = :t",
}
# one run at a time: the first returns one row, true when this session got the lock, and never waits; the lock
# belongs to the session, not a transaction. SQLite and Oracle have none (SQLite's writer lock serializes).
_LOCK = {
    "postgresql": ("SELECT pg_try_advisory_lock(4841424142555341)",  # any fixed key; advisory locks are per database
                   "SELECT pg_advisory_unlock(4841424142555341)"),
    "mysql": ("SELECT GET_LOCK(CONCAT('hayabusa_migrate:', DATABASE()), 0)",  # lock names are server-wide
              "SELECT RELEASE_LOCK(CONCAT('hayabusa_migrate:', DATABASE()))"),
    "mssql": ("SET NOCOUNT ON; DECLARE @r int; EXEC @r = sp_getapplock @Resource = 'hayabusa_migrate', "
              "@LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 0; "
              "SELECT CASE WHEN @r >= 0 THEN 1 ELSE 0 END",
              "EXEC sp_releaseapplock @Resource = 'hayabusa_migrate', @LockOwner = 'Session'"),
}
_TRANSACTIONAL_DDL = ("postgresql", "sqlite", "mssql")  # MySQL and Oracle commit DDL immediately


def _history(db):
    """the history table's name, quoted: Oracle would upper-case it otherwise"""
    return {"mysql": "`%s`", "mssql": "[%s]"}.get(db.dialect.name, '"%s"') % HISTORY


def table_columns(db, table):
    """-> the column names of table, [] when it does not exist"""
    return [r[0] for r in db._named(_COLUMNS[db.dialect.name], {"t": table}).rows]


class Migration:
    """Migration(name, up, down=None): up and down are functions that get the database. Without down it
    cannot be reverted."""

    def __init__(self, name, up, down=None):
        if not name or len(name) > 200:
            raise ValueError("migration name must be 1-200 characters")
        if not callable(up) or not (down is None or callable(down)):
            raise TypeError("migration %s: up and down must be functions that take the database" % name)
        self.name, self.up, self.down = name, up, down


def _load(migrations):
    """a list of Migration, or the path of a folder of migration files, which run in order of file name"""
    if isinstance(migrations, _db.Database):
        migrations = migrations.migrations
    if not isinstance(migrations, (str, os.PathLike)):
        out = list(migrations)
    else:
        out = []
        for stem in _stems(migrations):
            ns = runpy.run_path(os.path.join(migrations, stem + ".py"))
            if "up" not in ns:
                raise ValueError("migration %s defines no up(db)" % stem)
            out.append(Migration(stem, ns["up"], ns.get("down")))
    if len({m.name for m in out}) != len(out):
        raise ValueError("duplicate migration names")
    return out


def _stems(path):
    return sorted(f[:-3] for f in os.listdir(path) if f.endswith(".py") and f[0] not in "_.") if os.path.isdir(path) else []


def _find(migs, to):
    """the migration with this name, or the only one whose name starts with it ("0003")"""
    hits = [m for m in migs if m.name == to] or [m for m in migs if m.name.startswith(to)]
    if len(hits) != 1:
        raise ValueError("%r matches %s" % (to, "several migrations" if hits else "no migration"))
    return hits[0]


def _applied(db, create=False):
    """-> the names applied, in the order they were applied"""
    if not table_columns(db, HISTORY):
        if not create:
            return []
        # applied is ISO 8601 text in UTC: the same on every database and driver
        db.execute_raw("CREATE TABLE %s (name VARCHAR(200) NOT NULL PRIMARY KEY, applied VARCHAR(32) NOT NULL)"
                       % _history(db))
    return [r[0] for r in db._execute("SELECT name FROM %s ORDER BY applied, name" % _history(db)).rows]


def _run(db, name, fn, up):
    """call one migration's function, then record it (up) or forget it (down)"""
    d = db.dialect.name
    if d == "sqlite":  # table rebuilds must not fire ON DELETE CASCADE: FK enforcement off, checked at the end
        db.execute_raw("PRAGMA foreign_keys = OFF")
    try:
        with db.transaction() if d in _TRANSACTIONAL_DDL else contextlib.nullcontext():
            fn(db)
            if d == "sqlite":
                bad = db._execute("PRAGMA foreign_key_check").rows
                if bad:
                    raise IntegrityError("migration %s breaks foreign keys: %r" % (name, bad[:5]))
            if up:
                now = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="microseconds")
                db.execute("INSERT INTO %s (name, applied) VALUES (:n, :a)" % _history(db), n=name, a=now)
            else:
                db.execute("DELETE FROM %s WHERE name = :n" % _history(db), n=name)
    finally:
        if d == "sqlite":
            db.execute_raw("PRAGMA foreign_keys = ON")


@contextlib.contextmanager
def _lock(db):
    """one upgrade()/downgrade() at a time per database, across processes and servers: servers that all
    migrate on start take turns, and the later ones find nothing left to do. PostgreSQL, MySQL and SQL
    Server only; the lock is the session's, so a run that dies releases it."""
    lock = _LOCK.get(db.dialect.name)
    with db._pin():
        if lock is None:
            yield
            return
        end = time.monotonic() + LOCK_WAIT
        while not db._execute(lock[0]).rows[0][0]:  # polled: a blocking wait would hit query_timeout
            if time.monotonic() > end:
                raise DatabaseError("another migration run still holds the lock after %g s" % LOCK_WAIT)
            time.sleep(0.5)
        try:
            yield
        finally:
            with contextlib.suppress(Exception):  # a lost connection has already released it
                db._execute(lock[1])


def upgrade(db, migrations=None, dry_run=False, to=None):
    """apply each migration not yet recorded, in order -> names applied (with dry_run, the names it would
    apply; nothing runs). migrations is a list of Migration or the path of a folder of migration files, by
    default db.migrations; `to` stops after that one.
    Each migration runs in one transaction on PostgreSQL, SQLite and SQL Server (all-or-nothing). MySQL and
    Oracle commit DDL immediately, so a failure there can leave a migration half-applied.
    Migrations the database applied that are not in `migrations` (from another branch) are logged, not touched."""
    migs = _load(db if migrations is None else migrations)
    names = {m.name for m in migs}
    if to is not None:
        migs = migs[:migs.index(_find(migs, to)) + 1]
    if dry_run:
        done = _applied(db)
        return [m.name for m in migs if m.name not in done]
    out = []
    with _lock(db):
        done = _applied(db, create=True)  # read under the lock: another server may just have applied some
        unknown = set(done) - names
        if unknown:
            _log.warning("applied to the database but not in the migrations: %s", ", ".join(sorted(unknown)))
        for m in migs:
            if m.name not in done:
                _run(db, m.name, m.up, True)
                out.append(m.name)
    return out


def downgrade(db, migrations=None, dry_run=False, to=None):
    """revert applied migrations, newest first, by calling their down(db) -> names reverted (with dry_run,
    the names it would revert). Without `to` only the last applied one is reverted; to=name goes back to that
    migration, which stays applied; to="base" reverts all. Nothing runs if one of them has no down."""
    migs = _load(db if migrations is None else migrations)
    with contextlib.nullcontext() if dry_run else _lock(db):
        done = _applied(db)
        todo = [m for m in (migs if to in (None, "base") else migs[migs.index(_find(migs, to)) + 1:]) if m.name in done]
        todo = todo[::-1][:1] if to is None else todo[::-1]
        for m in todo:
            if m.down is None:
                raise ValueError("migration %s has no down(db): it cannot be reverted" % m.name)
        for m in () if dry_run else todo:
            _run(db, m.name, m.down, False)
        return [m.name for m in todo]


def status(db, migrations=None):
    """-> {"applied": names in both, "pending": names not yet applied, "unknown": names the database applied
    that migrations (by default db.migrations) does not hold, e.g. from another branch}. Changes nothing."""
    names = [m.name for m in _load(db if migrations is None else migrations)]
    done = _applied(db)
    return {"applied": [n for n in names if n in done], "pending": [n for n in names if n not in done],
            "unknown": [n for n in done if n not in names]}


# =====================================================================================================
# migration files
# =====================================================================================================
def _write(path, name, text, dry_run=False):
    """write text as the next numbered file in path -> its path (with dry_run, text and nothing written)"""
    if dry_run:
        return text
    os.makedirs(path, exist_ok=True)
    n = max([int(x[:4]) for x in _stems(path) if x[:4].isdigit()], default=0) + 1
    file = os.path.join(path, "%04d_%s.py" % (n, re.sub(r"\W+", "_", name).strip("_").lower() or "auto"))
    with open(file, "x", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return file


def new(path, name, dry_run=False):
    """write the next numbered migration file in path, with up(db) and down(db) to fill in -> its path"""
    text = ('"""%s"""\n\n\ndef up(db):\n    raise NotImplementedError("write the change: db.execute(...)")\n\n\n'
            'def down(db):\n    raise NotImplementedError("undo it; without down(db) the migration cannot be reverted")\n'
            % name.replace('"', "'"))
    return _write(path, name, text, dry_run)
