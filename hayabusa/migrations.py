"""migrations: numbered files of schema changes, applied once per database and recorded in it. Needs no models.

    from hayabusa import migrations
    db = Database(url, migrations="migrations")         # each database has its own folder (default "migrations")
    migrations.new(db.migrations, "add_status")         # writes migrations/0001_add_status.py to fill in:

        from hayabusa import migrations
        up = [migrations.RunSQL("ALTER TABLE tickets ADD status VARCHAR(20)")]
        down = [migrations.RunSQL("ALTER TABLE tickets DROP COLUMN status")]

    migrations.upgrade(db)                              # apply every file not yet applied, in order of file name
    migrations.downgrade(db)                            # revert the last one applied
    migrations.status(db)                               # -> {"applied": [...], "pending": [...], "unknown": [...]}

A file sets `up` (a list of operations), `down` (the operations that undo them, or None), and optionally `pre`
(preconditions) and `on_fail`. Each database records what it applied in its hayabusa_migrations table.
hayabusa.orm adds schema operations built from models, and writes these files from the models (make_migration).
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

__all__ = ["Migration", "Operation", "RunSQL", "RunPython", "Precondition", "TableExists", "ColumnExists",
           "SQLCheck", "Not", "PreconditionFailed", "upgrade", "downgrade", "status", "new", "table_columns"]

_log = logging.getLogger("hayabusa")
HISTORY = "hayabusa_migrations"
LOCK_WAIT = 600.0  # seconds upgrade()/downgrade() wait for another server's migration run to end


class PreconditionFailed(Exception):
    """a migration's precondition is false and its on_fail is halt"""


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


def _table(x):
    """a model class stands for its table"""
    meta = getattr(x, "_meta", None)
    return meta.table if meta is not None else x


# =====================================================================================================
# operations and preconditions
# =====================================================================================================
class Operation:
    def sql(self, db):
        """-> list of SQL statements for this database"""
        raise NotImplementedError

    def run(self, db):
        for stmt in self.sql(db):
            db._execute(stmt)

    def state(self, state):
        """apply this operation to a schema state {table: {"cols", "unique"}} (see orm.make_migration)"""

    def __repr__(self):
        return "%s(%s)" % (type(self).__name__, ", ".join("%s=%r" % kv for kv in vars(self).items()))


class RunSQL(Operation):
    """RunSQL("UPDATE tickets SET status_id = :new WHERE status_id = :old", new="closed", old="legacy"), run
    as db.execute(). Pass a dict for SQL that differs per database: RunSQL({"postgresql": "...", "*": "..."})"""

    def __init__(self, sql, **params):
        self.statements, self.params = sql, params

    def run(self, db):
        for stmt in self.sql(db):
            db.execute(stmt, **self.params)

    def sql(self, db):
        s = self.statements
        if isinstance(s, dict):
            s = s.get(db.dialect.name, s.get("*"))
            if s is None:
                raise ValueError("RunSQL has no statement for %s" % db.dialect.name)
        return [s] if isinstance(s, str) else list(s)


class RunPython(Operation):
    """RunPython(fn) calls fn(db) inside the migration, for changes to data. With the ORM, query through the
    database you are given, Status.objects.using(db), and use the models as they are when the migration
    runs: a model that later loses a column the code reads breaks the old migration."""

    def __init__(self, fn):
        self.fn = fn

    def sql(self, db):
        return ["-- python: %s" % getattr(self.fn, "__name__", self.fn)]

    def run(self, db):
        self.fn(db)


class Precondition:
    """a check a migration runs before its operations: call it with the database -> true or false.
    A plain function fn(db) works as a precondition too."""

    def __call__(self, db):
        raise NotImplementedError

    __repr__ = Operation.__repr__


class TableExists(Precondition):
    def __init__(self, model_or_table):
        self.table = _table(model_or_table)

    def __call__(self, db):
        return bool(table_columns(db, self.table))


class ColumnExists(Precondition):
    def __init__(self, model_or_table, column):
        self.table, self.column = _table(model_or_table), column

    def __call__(self, db):
        return self.column.lower() in {c.lower() for c in table_columns(db, self.table)}


class SQLCheck(Precondition):
    """SQLCheck("SELECT COUNT(*) FROM tickets WHERE status_id = 'legacy'", 0): true when the first value the
    query returns equals expect"""

    def __init__(self, sql, expect):
        self.sql, self.expect = sql, expect

    def __call__(self, db):
        rows = db._execute(self.sql).rows
        return bool(rows) and rows[0][0] == self.expect


class Not(Precondition):
    def __init__(self, pre):
        self.pre = pre

    def __call__(self, db):
        return not self.pre(db)


# =====================================================================================================
# migrations and the runner
# =====================================================================================================
class Migration:
    """Migration(name, *operations, down=[operations that undo them], pre=[preconditions], on_fail="halt").
    Without down it cannot be reverted. When a precondition is false, on_fail decides: "halt" raises
    PreconditionFailed, "skip" leaves the migration pending (it is checked again next time), "mark_ran"
    records it as applied without running it."""

    def __init__(self, name, *operations, down=None, pre=(), on_fail="halt"):
        if not name or len(name) > 200:
            raise ValueError("migration name must be 1-200 characters")
        if on_fail not in ("halt", "skip", "mark_ran"):
            raise ValueError("on_fail must be 'halt', 'skip' or 'mark_ran'")
        self.name, self.operations, self.down, self.pre, self.on_fail = name, operations, down, pre, on_fail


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
            out.append(Migration(stem, *ns.get("up", ()), down=ns.get("down"), pre=ns.get("pre", ()),
                                 on_fail=ns.get("on_fail", "halt")))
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
    """-> {name: whether its operations ran}, in the order they were applied"""
    if not table_columns(db, HISTORY):
        if not create:
            return {}
        # applied is ISO 8601 text in UTC: the same on every database and driver
        db.execute_raw("CREATE TABLE %s (name VARCHAR(200) NOT NULL PRIMARY KEY, applied VARCHAR(32) NOT NULL, "
                       "ran SMALLINT NOT NULL)" % _history(db))
    rows = db._execute("SELECT name, ran FROM %s ORDER BY applied, name" % _history(db)).rows
    return {n: bool(r) for n, r in rows}


def _record(db, name, ran=True):
    now = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="microseconds")
    db.execute("INSERT INTO %s (name, applied, ran) VALUES (:n, :a, :r)" % _history(db), n=name, a=now, r=int(ran))


def _run(db, name, ops, up):
    """run one migration's operations, then record it (up) or forget it (down)"""
    d = db.dialect.name
    if d == "sqlite":  # table rebuilds must not fire ON DELETE CASCADE: FK enforcement off, checked at the end
        db.execute_raw("PRAGMA foreign_keys = OFF")
    try:
        with db.transaction() if d in _TRANSACTIONAL_DDL else contextlib.nullcontext():
            for op in ops:  # one at a time: later operations see earlier changes
                op.run(db)
            if d == "sqlite":
                bad = db._execute("PRAGMA foreign_key_check").rows
                if bad:
                    raise IntegrityError("migration %s breaks foreign keys: %r" % (name, bad[:5]))
            if up:
                _record(db, name)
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
    """apply each migration not yet recorded, in order -> names applied (or, with dry_run, {name: [sql]}).
    migrations is a list of Migration or the path of a folder of migration files, by default db.migrations;
    `to` stops after that one.
    Each migration runs in one transaction on PostgreSQL, SQLite and SQL Server (all-or-nothing). MySQL and
    Oracle commit DDL immediately, so a failure there can leave a migration half-applied.
    Preconditions are checked when a migration is about to run; dry_run does not check them.
    Migrations the database applied that are not in `migrations` (from another branch) are logged, not touched."""
    migs = _load(db if migrations is None else migrations)
    names = {m.name for m in migs}
    if to is not None:
        migs = migs[:migs.index(_find(migs, to)) + 1]
    if dry_run:
        done = _applied(db)
        return {m.name: [s for op in m.operations for s in op.sql(db)] for m in migs if m.name not in done}
    out = []
    with _lock(db):
        done = _applied(db, create=True)  # read under the lock: another server may just have applied some
        unknown = set(done) - names
        if unknown:
            _log.warning("applied to the database but not in the migrations: %s", ", ".join(sorted(unknown)))
        for m in migs:
            if m.name in done:
                continue
            failed = next((p for p in m.pre if not p(db)), None)
            if failed is None:
                _run(db, m.name, m.operations, True)
            elif m.on_fail == "halt":
                raise PreconditionFailed("migration %s: precondition %r is false" % (m.name, failed))
            elif m.on_fail == "skip":
                _log.warning("migration %s skipped: precondition %r is false", m.name, failed)
                continue
            else:
                _log.warning("migration %s marked as applied without running: precondition %r is false",
                             m.name, failed)
                _record(db, m.name, ran=False)
            out.append(m.name)
    return out


def downgrade(db, migrations=None, dry_run=False, to=None):
    """revert applied migrations, newest first, by running their `down` operations -> names reverted (or, with
    dry_run, {name: [sql]}). Without `to` only the last applied one is reverted; to=name goes back to that
    migration, which stays applied; to="base" reverts all. Nothing runs if one of them has no `down`."""
    migs = _load(db if migrations is None else migrations)
    with contextlib.nullcontext() if dry_run else _lock(db):
        done = _applied(db)
        todo = [m for m in (migs if to in (None, "base") else migs[migs.index(_find(migs, to)) + 1:]) if m.name in done]
        todo = todo[::-1][:1] if to is None else todo[::-1]
        for m in todo:
            if m.down is None and done[m.name]:
                raise ValueError("migration %s has no down operations: it cannot be reverted" % m.name)
        if dry_run:  # (a migration marked as applied only loses its record)
            return {m.name: [s for op in m.down for s in op.sql(db)] if done[m.name] else [] for m in todo}
        for m in todo:
            _run(db, m.name, m.down if done[m.name] else (), False)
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
    """write the next numbered migration file in path, with empty up and down lists to fill in -> its path"""
    text = '"""%s"""\nfrom hayabusa import migrations  # noqa: F401\n\nup = [\n]\n\ndown = [\n]\n' % name.replace('"', "'")
    return _write(path, name, text, dry_run)
