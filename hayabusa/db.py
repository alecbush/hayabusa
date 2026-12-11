"""hayabusa.db: databases and models for hayabusa, on PostgreSQL, MySQL/MariaDB, SQLite, SQL Server and Oracle.

    from hayabusa.db import Avg, Count, Database, DateTime, Decimal, F, ForeignKey, JSON, migrate, Model, Q, Text, sql
    db = Database("postgresql://user:pass@localhost/app")    # or sqlite:///app.db, mysql://..., mssql://..., oracle://...

    class Author(Model):
        name = Text(max_length=100)
        email = Text(max_length=200, unique=True)
        joined = DateTime(auto_now_add=True)

    class Book(Model):
        title = Text(max_length=200, index=True)
        price = Decimal(10, 2, default=0)
        author = ForeignKey(Author, related_name="books", on_delete="CASCADE")
        tags = JSON(default=list)

    db.bind([Author, Book])                                       # these models use db
    migrate([Author, Book])                                   # create/add only; never drops

    a = Author.create(name="Ann", email="ann@example.com")
    Book.create(title="Go", price=12, author=a)
    Author.upsert(on="email", email="ann@example.com", name="Ann B.")  # insert, or update the matching row
    cheap = Book.filter(price__lt=20, author__name__icontains="an").order_by("-price")[:10]
    for b in cheap.select_related("author"):
        print(b.title, b.author.name)
    Book.filter(author=a).update(price=F("price") * 2)
    Q(price__gt=10) | ~Q(title__startswith="G")
    Book.aggregate(n=Count("id"), avg=Avg("price"))
    db.select("a.name", n=Count("*")).from_("books b").join("authors a", "a.id", "b.author_id") \
        .group_by("a.name").having(n__gt=1).order_by("-n").all()     # query builder -> [{"name": ..., "n": 2}]
    db.update("books").set(price=0).where(id=7).execute()
    db.sql("SELECT title FROM books WHERE price < :max", max=20).all()   # native SQL -> [{"title": "Go"}]
    with db.transaction():
        ...

Drivers: SQLite uses the stdlib sqlite3. PostgreSQL needs psycopg 3, MySQL/MariaDB needs PyMySQL
(or mysqlclient), SQL Server needs pyodbc, Oracle needs python-oracledb. Identifiers only ever come from
model definitions and are quoted; every value is sent as a bound parameter.
"""
import contextlib
import copy
import datetime as _dt
import decimal as _decimal
import json as _json
import logging
import os
import re
import runpy
import threading
import time
import uuid as _uuid
from urllib.parse import parse_qsl, unquote, urlsplit

__all__ = ["Database", "Model", "sql", "ident", "Int", "BigInt", "Float", "Decimal", "Text", "Bool", "DateTime",
           "Date", "Time", "JSON", "Bytes", "UUID", "ForeignKey", "ManyToMany", "Q", "F", "Count", "Sum", "Avg",
           "Min", "Max",
           "migrate", "drop_tables", "diff", "Migration", "apply_migrations", "RenameColumn", "DropColumn",
           "AlterColumn", "RenameTable", "DropTable", "AddIndex", "CreateTables", "RunSQL", "RebuildTable",
           "upgrade", "downgrade", "DropIndex", "RunPython", "table", "make_migration",
           "TableExists", "ColumnExists", "SQLCheck", "Not", "PreconditionFailed",
           "ValidationError", "DoesNotExist", "MultipleObjectsReturned",
           "IntegrityError", "DatabaseError"]


class DatabaseError(Exception):
    pass


class IntegrityError(DatabaseError):
    """unique, foreign key, not-null or check constraint violated"""


class DoesNotExist(Exception):
    pass


class MultipleObjectsReturned(Exception):
    pass


class PreconditionFailed(Exception):
    """a migration's precondition is false and its on_fail is halt"""


class ValidationError(ValueError):
    def __init__(self, errors):
        super().__init__("; ".join("%s: %s" % kv for kv in errors.items()))
        self.errors = errors


_NOTSET = object()
FAIL_FAST_SECONDS = 2.0  # after a failed connect, fail at once for this long instead of waiting again
_UTC = _dt.timezone.utc
_log = logging.getLogger("hayabusa")


# =====================================================================================================
# dialects: everything that differs between databases
# =====================================================================================================
class Dialect:
    name = "?"
    native = frozenset()         # field kinds the driver already returns as the right Python type
    q = '"'                      # identifier quote character (MySQL `, SQL Server [ ])
    supports_returning = True    # INSERT ... RETURNING
    bool_type = "BOOLEAN"
    ilike = False                # native ILIKE

    def quote(self, ident):
        return '"%s"' % ident.replace('"', '""')

    def __init__(self):
        self._qc = {}  # quoted identifiers and "alias.column" strings: the same few are used by every query
        self._sql = {}  # query shape -> its SQL, so a repeated query skips the compiler (QuerySet._fetch)
        q = self.quote
        self.qcol = lambda alias, col, _c=self._qc: _c.get((alias, col)) or _c.setdefault(
            (alias, col), "%s.%s" % (alias, q(col)) if alias else q(col))

    def param(self, n):
        return "?"

    def limit(self, sql, limit, offset, ordered):
        if limit is None and not offset:
            return sql
        if limit is None:
            return "%s LIMIT %d OFFSET %d" % (sql, self.no_limit, offset)
        return "%s LIMIT %d OFFSET %d" % (sql, limit, offset or 0)

    no_limit = -1

    def like(self, lhs, rhs, insensitive):
        if insensitive and not self.ilike:
            return "LOWER(%s) LIKE LOWER(%s) ESCAPE '!'" % (lhs, rhs)
        return "%s %s %s ESCAPE '!'" % (lhs, "ILIKE" if insensitive else "LIKE", rhs)

    def autoinc_pk(self, big):
        raise NotImplementedError

    def column_type(self, field):
        raise NotImplementedError

    def columns_sql(self):
        """-> SQL returning one row per column name of table $1 in the current schema"""
        raise NotImplementedError

    # one migration run at a time: try_lock returns one row, true when this session got the lock, and never
    # waits; the lock belongs to the session, not a transaction. None: the database has no such lock.
    try_lock = unlock = None

    def savepoint(self, name):
        return "SAVEPOINT %s" % name

    def release(self, name):
        return "RELEASE SAVEPOINT %s" % name

    def rollback_to(self, name):
        return "ROLLBACK TO SAVEPOINT %s" % name

    # value adaptation (driver-level differences)
    def to_db(self, field, v):
        return v

    def empty_false(self):
        return "1=0"

    def concat_insert_returning(self, table, cols, placeholders, ret):
        return "INSERT INTO %s (%s) VALUES (%s) RETURNING %s" % (table, ", ".join(cols), ", ".join(placeholders), ret)

    def insert_default_values(self, table, ret):
        return "INSERT INTO %s DEFAULT VALUES" % table + (" RETURNING %s" % ret if ret else "")

    def upsert(self, table, cols, ph, conflict, update):
        """insert one row; when it duplicates the conflict columns, set the update columns instead (none: keep
        the row). Every name comes quoted."""
        sql = "INSERT INTO %s (%s) VALUES (%s) ON CONFLICT (%s) " % (table, ", ".join(cols), ", ".join(ph),
                                                                     ", ".join(conflict))
        if not update:
            return sql + "DO NOTHING"
        return sql + "DO UPDATE SET " + ", ".join("%s = excluded.%s" % (c, c) for c in update)


class PostgresDialect(Dialect):
    name = "postgresql"
    try_lock = "SELECT pg_try_advisory_lock(4841424142555341)"  # any fixed key; advisory locks are per database
    unlock = "SELECT pg_advisory_unlock(4841424142555341)"
    ilike = True
    # psycopg decodes every one of these itself (timestamps arrive in UTC: the session time zone)
    native = frozenset({"int", "bigint", "float", "text", "bool", "date", "time", "json", "bytes", "uuid", "decimal",
                        "datetime"})

    def param(self, n):
        return "$%d" % n

    def limit(self, sql, limit, offset, ordered):
        if limit is None and not offset:
            return sql
        return sql + ("" if limit is None else " LIMIT %d" % limit) + (" OFFSET %d" % offset if offset else "")

    def autoinc_pk(self, big):
        return ("BIGINT" if big else "INTEGER") + " GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"

    def column_type(self, f):
        k = f.kind
        return {"int": "INTEGER", "bigint": "BIGINT", "float": "DOUBLE PRECISION", "bool": "BOOLEAN",
                "date": "DATE", "time": "TIME", "json": "JSONB", "bytes": "BYTEA", "uuid": "UUID",
                "decimal": "NUMERIC(%d,%d)" % (f.max_digits, f.places),
                "text": "VARCHAR(%d)" % f.max_length if f.max_length else "TEXT",
                "datetime": "TIMESTAMPTZ" if f.tz else "TIMESTAMP"}[k]

    def columns_sql(self):
        return "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = $1"

    def to_db(self, f, v):
        if f.kind == "json" and v is not None:  # psycopg would send a list as an array and refuse a dict
            return _json.dumps(v, separators=(",", ":"))
        return v


class SQLiteDialect(Dialect):
    name = "sqlite"
    native = frozenset({"int", "bigint", "float", "text", "bytes"})

    def autoinc_pk(self, big):
        return "INTEGER PRIMARY KEY AUTOINCREMENT"

    def column_type(self, f):
        # SQLite has type affinity only; timestamps are stored as ISO text
        # DECIMAL gets NUMERIC affinity: compares and sorts as a number (exact to ~15 significant digits)
        return {"int": "INTEGER", "bigint": "INTEGER", "float": "REAL", "bool": "INTEGER", "date": "TEXT",
                "time": "TEXT", "json": "TEXT", "bytes": "BLOB", "uuid": "TEXT",
                "decimal": "DECIMAL(%d,%d)" % (f.max_digits, f.places),
                "text": "VARCHAR(%d)" % f.max_length if f.max_length else "TEXT", "datetime": "TEXT"}[f.kind]

    def columns_sql(self):
        return "SELECT name FROM pragma_table_info(?)"

    def to_db(self, f, v):
        if v is None:
            return None
        k = f.kind
        if k == "datetime" or k == "date" or k == "time":
            if k == "datetime" and f.tz and v.tzinfo is not None:
                v = v.astimezone(_UTC)
            return v.isoformat()
        if k == "decimal" or k == "uuid":
            return str(v)
        if k == "json":
            return _json.dumps(v, separators=(",", ":"))
        if k == "bool":
            return 1 if v else 0
        return v


class MySQLDialect(Dialect):
    name = "mysql"
    try_lock = "SELECT GET_LOCK(CONCAT('hayabusa_migrate:', DATABASE()), 0)"  # lock names are server-wide
    unlock = "SELECT RELEASE_LOCK(CONCAT('hayabusa_migrate:', DATABASE()))"
    supports_returning = False
    no_limit = 18446744073709551615

    def quote(self, ident):
        return "`%s`" % ident.replace("`", "``")

    def param(self, n):
        return "%s"

    def autoinc_pk(self, big):
        return ("BIGINT" if big else "INT") + " AUTO_INCREMENT PRIMARY KEY"

    def column_type(self, f):
        k = f.kind
        if k == "text":  # MySQL cannot index or make unique a TEXT column without a length
            return "VARCHAR(%d)" % (f.max_length or 255) if (f.max_length or f.unique or f.index) else "LONGTEXT"
        return {"int": "INT", "bigint": "BIGINT", "float": "DOUBLE", "bool": "TINYINT(1)", "date": "DATE",
                "time": "TIME(6)", "json": "JSON", "bytes": "LONGBLOB", "uuid": "CHAR(36)",
                "decimal": "DECIMAL(%d,%d)" % (f.max_digits, f.places), "datetime": "DATETIME(6)"}[k]

    def columns_sql(self):
        return "SELECT column_name FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = %s"

    def to_db(self, f, v):
        if v is None:
            return None
        k = f.kind
        if k == "datetime" and v.tzinfo is not None:  # DATETIME has no zone: store UTC
            return v.astimezone(_UTC).replace(tzinfo=None)
        if k == "uuid":
            return str(v)
        if k == "json":
            return _json.dumps(v, separators=(",", ":"))
        return v

    def insert_default_values(self, table, ret):
        return "INSERT INTO %s () VALUES ()" % table

    def upsert(self, table, cols, ph, conflict, update):
        # MySQL matches on any unique key, not only the conflict columns; c = c is how it changes nothing
        sets = ["%s = VALUES(%s)" % (c, c) for c in update] or ["%s = %s" % (conflict[0], conflict[0])]
        return "INSERT INTO %s (%s) VALUES (%s) ON DUPLICATE KEY UPDATE %s" % (table, ", ".join(cols), ", ".join(ph),
                                                                           ", ".join(sets))


class MSSQLDialect(Dialect):
    name = "mssql"
    try_lock = ("SET NOCOUNT ON; DECLARE @r int; EXEC @r = sp_getapplock @Resource = 'hayabusa_migrate', "
                "@LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 0; "
                "SELECT CASE WHEN @r >= 0 THEN 1 ELSE 0 END")
    unlock = "EXEC sp_releaseapplock @Resource = 'hayabusa_migrate', @LockOwner = 'Session'"
    supports_returning = False   # uses OUTPUT INSERTED.* instead

    def quote(self, ident):
        return "[%s]" % ident.replace("]", "]]")

    def limit(self, sql, limit, offset, ordered):
        if limit is None and not offset:
            return sql
        if not ordered:
            sql += " ORDER BY (SELECT NULL)"  # OFFSET/FETCH requires ORDER BY
        sql += " OFFSET %d ROWS" % (offset or 0)
        return sql + (" FETCH NEXT %d ROWS ONLY" % limit if limit is not None else "")

    def autoinc_pk(self, big):
        return ("BIGINT" if big else "INT") + " IDENTITY(1,1) PRIMARY KEY"

    def column_type(self, f):
        k = f.kind
        if k == "text":  # NVARCHAR(MAX) cannot be indexed
            return "NVARCHAR(%d)" % (f.max_length or 450) if (f.max_length or f.unique or f.index) else "NVARCHAR(MAX)"
        return {"int": "INT", "bigint": "BIGINT", "float": "FLOAT", "bool": "BIT", "date": "DATE", "time": "TIME",
                "json": "NVARCHAR(MAX)", "bytes": "VARBINARY(MAX)", "uuid": "UNIQUEIDENTIFIER",
                "decimal": "DECIMAL(%d,%d)" % (f.max_digits, f.places),
                "datetime": "DATETIMEOFFSET" if f.tz else "DATETIME2"}[k]

    def columns_sql(self):
        return "SELECT column_name FROM information_schema.columns WHERE table_schema = SCHEMA_NAME() AND table_name = ?"

    def savepoint(self, name):
        return "SAVE TRANSACTION %s" % name

    def release(self, name):
        return None  # SQL Server has no RELEASE

    def rollback_to(self, name):
        return "ROLLBACK TRANSACTION %s" % name

    def to_db(self, f, v):
        if v is None:
            return None
        if f.kind == "uuid":
            return str(v)
        if f.kind == "json":
            return _json.dumps(v, separators=(",", ":"))
        if f.kind == "bool":
            return 1 if v else 0
        return v

    def concat_insert_returning(self, table, cols, placeholders, ret):
        out = ", ".join("INSERTED." + c for c in ret.split(", "))
        return "INSERT INTO %s (%s) OUTPUT %s VALUES (%s)" % (table, ", ".join(cols), out, ", ".join(placeholders))

    def insert_default_values(self, table, ret):
        out = ", ".join("INSERTED." + c for c in ret.split(", "))
        return "INSERT INTO %s OUTPUT %s DEFAULT VALUES" % (table, out)

    def upsert(self, table, cols, ph, conflict, update):
        # HOLDLOCK: without it two MERGEs can both miss the row and both insert
        src = "(SELECT %s) AS src" % ", ".join("%s AS %s" % (p, c) for p, c in zip(ph, cols))
        return _merge(table + " WITH (HOLDLOCK) AS tgt", src, cols, conflict, update) + ";"


class OracleDialect(Dialect):
    name = "oracle"
    supports_returning = False   # RETURNING ... INTO needs out-binds; we re-select by ROWID instead
    bool_type = "NUMBER(1)"

    def param(self, n):
        return ":%d" % n

    def limit(self, sql, limit, offset, ordered):
        if limit is None and not offset:
            return sql
        sql += " OFFSET %d ROWS" % (offset or 0)
        return sql + (" FETCH NEXT %d ROWS ONLY" % limit if limit is not None else "")

    def autoinc_pk(self, big):
        return "NUMBER(%d) GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY" % (19 if big else 10)

    def column_type(self, f):
        k = f.kind
        if k == "text":  # CLOB cannot be unique or indexed
            return "VARCHAR2(%d CHAR)" % (f.max_length or 4000) if (f.max_length or f.unique or f.index) else "CLOB"
        return {"int": "NUMBER(10)", "bigint": "NUMBER(19)", "float": "BINARY_DOUBLE", "bool": "NUMBER(1)",
                "date": "DATE", "time": "VARCHAR2(18)", "json": "CLOB", "bytes": "BLOB", "uuid": "VARCHAR2(36)",
                "decimal": "NUMBER(%d,%d)" % (f.max_digits, f.places),
                "datetime": "TIMESTAMP WITH TIME ZONE" if f.tz else "TIMESTAMP"}[k]

    def columns_sql(self):
        return "SELECT column_name FROM user_tab_columns WHERE table_name = :1"

    def release(self, name):
        return None

    def to_db(self, f, v):
        if v is None:
            return None
        k = f.kind
        if k == "uuid":
            return str(v)
        if k == "json":
            return _json.dumps(v, separators=(",", ":"))
        if k == "bool":
            return 1 if v else 0
        if k == "time":
            return v.isoformat()
        return v

    def empty_false(self):
        return "1=0"

    def upsert(self, table, cols, ph, conflict, update):
        src = "(SELECT %s FROM dual) src" % ", ".join("%s %s" % (p, c) for p, c in zip(ph, cols))
        return _merge(table + " tgt", src, cols, conflict, update)


def _merge(target, source, cols, conflict, update):
    """MERGE, the upsert of SQL Server and Oracle"""
    sql = "MERGE INTO %s USING %s ON (%s)" % (target, source, " AND ".join("tgt.%s = src.%s" % (c, c) for c in conflict))
    if update:
        sql += " WHEN MATCHED THEN UPDATE SET " + ", ".join("tgt.%s = src.%s" % (c, c) for c in update)
    return sql + " WHEN NOT MATCHED THEN INSERT (%s) VALUES (%s)" % (", ".join(cols), ", ".join("src." + c for c in cols))


# =====================================================================================================
# backends: connections, execution, transactions
# =====================================================================================================
class Result:
    __slots__ = ("columns", "rows", "rowcount", "lastrowid")

    def __init__(self, columns, rows, rowcount, lastrowid=None):
        self.columns, self.rows, self.rowcount, self.lastrowid = columns, rows, rowcount, lastrowid


class _Held:
    """one thread's connection. busy counts the statements, transactions and pins using it right now."""
    __slots__ = ("c", "busy", "thread")

    def __init__(self):
        self.c, self.busy, self.thread = None, 0, threading.current_thread()


class Database:
    """one database: a URL, a dialect, and one connection per thread"""

    def __init__(self, url, **options):
        u = urlsplit(url)
        self.url = url
        self.scheme = u.scheme.split("+")[0]
        self.options = dict(parse_qsl(u.query), **options)
        self._tl = threading.local()
        self._max = int(self.options.get("max_connections", 0))  # per process; 0 = one per thread, no limit
        self._wait = float(self.options.get("pool_timeout", 5))
        self._cv = threading.Condition()
        self._held = set()  # with max_connections: the threads that hold (or are opening) a connection
        self.models = []  # the models bound to this database, in the order bind() got them
        self._down_until = 0.0
        if hasattr(os, "register_at_fork"):  # a forked worker must not talk on its parent's connection
            os.register_at_fork(after_in_child=self._forget)
        self._u = u
        self.dialect = {"postgresql": PostgresDialect, "postgres": PostgresDialect, "sqlite": SQLiteDialect,
                        "mysql": MySQLDialect, "mariadb": MySQLDialect, "mssql": MSSQLDialect,
                        "sqlserver": MSSQLDialect, "oracle": OracleDialect}[self.scheme]()

    # -- connections ----------------------------------------------------------
    def _open(self):
        u, o = self._u, self.options
        user, pw = unquote(u.username or ""), unquote(u.password or "") or None
        dbname = unquote(u.path.lstrip("/"))
        if self.scheme in ("postgresql", "postgres"):
            import psycopg
            ssl = o.get("sslmode", "disable")
            qt = float(o.get("query_timeout", 10))
            # RawCursor: PostgreSQL's own $1 placeholders, and a literal % in SQL needs no escaping.
            # query_timeout: the server cancels a statement that runs longer, and TCP keepalives drop a
            # connection whose server stopped answering, so a worker never waits forever.
            return psycopg.connect(
                host=u.hostname or "127.0.0.1", port=u.port or 5432, user=user or "postgres",
                dbname=dbname or "postgres", password=pw, sslmode=ssl,
                sslrootcert=o.get("sslrootcert", "system" if ssl == "verify-full" else None),
                connect_timeout=max(2, round(float(o.get("connect_timeout", 5)))),  # libpq's minimum is 2 s
                options="-c timezone=UTC -c statement_timeout=%d" % (qt * 1000),
                keepalives_idle=max(1, round(qt)), keepalives_interval=1, keepalives_count=3,
                client_encoding="utf8", autocommit=True, cursor_factory=psycopg.RawCursor)
        if self.scheme == "sqlite":
            import sqlite3
            path = u.path[1:] if u.path.startswith("/") else u.path   # sqlite:///rel.db, sqlite:////abs.db
            # with max_connections an idle connection moves between threads; only one uses it at a time
            c = sqlite3.connect(path or ":memory:", timeout=float(o.get("timeout", 5)), isolation_level=None,
                                check_same_thread=not self._max)
            c.execute("PRAGMA foreign_keys = ON")
            if o.get("journal_mode", "wal") and path not in ("", ":memory:"):
                c.execute("PRAGMA journal_mode = %s" % ("WAL" if o.get("journal_mode", "wal") == "wal" else "DELETE"))
            return c
        if self.scheme in ("mysql", "mariadb"):
            try:
                import pymysql as mod
            except ImportError:
                import MySQLdb as mod  # mysqlclient
            return mod.connect(host=u.hostname or "127.0.0.1", port=u.port or 3306, user=user, password=pw or "",
                               database=dbname, charset="utf8mb4", autocommit=False,
                               connect_timeout=int(o.get("connect_timeout", 5)))
        if self.scheme in ("mssql", "sqlserver"):
            import pyodbc
            drv = o.get("driver", "ODBC Driver 18 for SQL Server")
            cs = "DRIVER={%s};SERVER=%s,%d;DATABASE=%s;UID=%s;PWD=%s;Encrypt=%s;TrustServerCertificate=%s" % (
                drv, u.hostname or "127.0.0.1", u.port or 1433, dbname, user, pw or "",
                o.get("encrypt", "yes"), o.get("trust_server_certificate", "no"))
            return pyodbc.connect(cs, autocommit=False, timeout=int(o.get("connect_timeout", 5)))
        if self.scheme == "oracle":
            import oracledb
            return oracledb.connect(user=user, password=pw, dsn="%s:%d/%s" % (u.hostname or "127.0.0.1",
                                                                              u.port or 1521, dbname))
        raise ValueError("unsupported database URL scheme %r" % self.scheme)

    def _forget(self):
        # after fork, in the child: drop the inherited connection without closing it (closing would send
        # a goodbye on the socket the parent still uses); the next query opens a fresh one
        h = getattr(self._tl, "h", None)
        self._inherited = h.c if h is not None else None
        self._tl = threading.local()
        self._cv = threading.Condition()  # the parent's may have been held by a thread that does not exist here
        self._held = set()

    def _connect(self):
        if time.monotonic() < self._down_until:  # the server just refused or timed out: don't make
            raise DatabaseError("database unavailable (recent connect failure)")  # every request wait for it
        try:
            return self._open()
        except Exception:
            self._down_until = time.monotonic() + FAIL_FAST_SECONDS
            raise

    def _conn(self):
        """-> this thread's connection, opened on first use. With max_connections the caller must call
        _release() when done: between uses another thread may take the connection over."""
        tl = self._tl
        h = getattr(tl, "h", None)
        if h is None:
            h = tl.h = _Held()
            tl.depth = 0
        if not self._max:
            c = h.c
            if c is None or getattr(c, "broken", False):
                if c is not None:
                    with contextlib.suppress(Exception):
                        c.close()
                    h.c = None
                c = h.c = self._connect()
                tl.depth = 0
            return c
        with self._cv:
            if h.c is not None and getattr(h.c, "broken", False):
                with contextlib.suppress(Exception):
                    h.c.close()
                h.c = None
                self._held.discard(h)
            end = time.monotonic() + self._wait
            while h.c is None:
                if len(self._held) < self._max:
                    self._held.add(h)  # reserves the place; the connection is opened below, outside the lock
                    break
                v = next((v for v in self._held if not v.busy or not v.thread.is_alive()), None)
                if v is not None:  # an idle connection, or one whose thread ended: take it over
                    self._held.discard(v)
                    self._held.add(h)
                    c, v.c = v.c, None
                    if v.busy and c is not None:  # its thread died in mid-use: the session state is unknown
                        with contextlib.suppress(Exception):
                            c.close()
                        c = None
                    h.c = c
                    break
                left = end - time.monotonic()
                if left <= 0:
                    raise DatabaseError("no free database connection after %g s (max_connections=%d)"
                                        % (self._wait, self._max))
                self._cv.wait(left)
            h.busy += 1
            if h.c is not None:
                return h.c
        try:
            h.c = self._connect()
        except BaseException:
            with self._cv:
                h.busy -= 1
                self._held.discard(h)
                self._cv.notify()
            raise
        tl.depth = 0
        return h.c

    def _release(self):
        if self._max:
            with self._cv:
                h = self._tl.h
                h.busy -= 1
                if not h.busy:
                    self._cv.notify()

    @contextlib.contextmanager
    def _pin(self):
        """keep this thread on one connection for the block: session state (locks, PRAGMAs) lives on it"""
        self._conn()
        try:
            yield
        finally:
            self._release()

    def close(self):
        h = getattr(self._tl, "h", None)
        if h is not None and h.c is not None:
            with self._cv:
                with contextlib.suppress(Exception):
                    h.c.close()
                h.c = None
                if not h.busy:  # in use: the place stays reserved for the reconnect
                    self._held.discard(h)
                    self._cv.notify()

    # -- execution ------------------------------------------------------------
    @property
    def _explicit_tx(self):
        """Postgres and SQLite run in autocommit mode and get explicit BEGIN/COMMIT; DB-API drivers
        for MySQL, SQL Server and Oracle keep an implicit transaction that we commit per statement."""
        return self.scheme in ("postgresql", "postgres", "sqlite")

    def _execute(self, sql, params=()):
        """run SQL with the database's own placeholders and a list of values -> Result"""
        c = self._conn()
        try:
            cur = c.cursor()
            try:
                cur.execute(sql, list(params))
                pr = getattr(cur, "pgresult", None)
                if pr is not None:  # psycopg: its description builds a Column object per column on every access
                    names = [pr.fname(i).decode() for i in range(pr.nfields)]
                else:
                    names = [d[0].lower() if self.scheme == "oracle" else d[0] for d in cur.description or ()]
                rows = [list(r) for r in cur.fetchall()] if names else []
                res = Result(names, rows, cur.rowcount, getattr(cur, "lastrowid", None))
            except Exception as e:
                if getattr(self._tl, "depth", 0) == 0 and not self._explicit_tx:
                    with contextlib.suppress(Exception):
                        c.rollback()
                if _is_disconnect(e):
                    self.close()  # reconnect on next use
                # psycopg appends DETAIL and CONTEXT lines to str(e): keep the server's one-line message
                raise _classify(getattr(getattr(e, "diag", None), "message_primary", None) or str(e), e) from None
            finally:
                with contextlib.suppress(Exception):
                    cur.close()
            if getattr(self._tl, "depth", 0) == 0 and not self._explicit_tx:
                c.commit()  # outside a transaction every statement commits by itself
            return res
        finally:
            self._release()

    @contextlib.contextmanager
    def transaction(self):
        """with db.transaction(): ... commit on success, roll back on exception. Nests via savepoints."""
        c = self._conn()
        try:
            depth = self._tl.depth
            explicit = self._explicit_tx
            if depth == 0:
                if explicit:
                    self.execute_raw("BEGIN")
            else:
                self.execute_raw(self.dialect.savepoint("sp%d" % depth))
            self._tl.depth = depth + 1
            try:
                yield self
            except BaseException:
                self._tl.depth = depth
                if depth == 0:
                    with contextlib.suppress(Exception):  # a dead connection has nothing to roll back
                        self.execute_raw("ROLLBACK") if explicit else c.rollback()
                else:
                    self.execute_raw(self.dialect.rollback_to("sp%d" % depth))
                raise
            self._tl.depth = depth
            if depth == 0:
                self.execute_raw("COMMIT") if explicit else c.commit()
            else:
                rel = self.dialect.release("sp%d" % depth)
                if rel:
                    self.execute_raw(rel)
        finally:
            self._release()

    def bind(self, models):
        """make these models (and their many-to-many link tables) use this database: db.bind([Author, Book]).
        A model uses one database at a time: binding it again moves it. Bind at startup, before requests."""
        models = list(models)
        for m in _with_links(models):
            m._meta.db = self
        self.models += [m for m in models if m not in self.models]

    def sql(self, text, **params):
        """native SQL with :name parameters -> a statement, run by .all(), .first(), .one(), .scalar() or .run():
        db.sql("SELECT * FROM books WHERE author_id = :a AND price < :p", a=ann, p=20).all(). Every value is
        sent bound, never pasted into the SQL. A model instance stands for its primary key; a list or tuple
        expands to one parameter per item, for IN (:ids); ident("name") gives a checked, quoted table or
        column name; a sql(...) fragment is put in as it is. Pass a dict for SQL that differs per database:
        db.sql({"postgresql": "...", "*": "..."})."""
        return SQL(text, params, self)

    @contextlib.contextmanager
    def connection(self):
        """with db.connection() as raw: the driver's own connection, for what nothing here covers (COPY, LISTEN,
        bulk loaders). It is this thread's connection, so it is inside the current transaction. Outside
        db.transaction(), committing is yours on MySQL, SQL Server and Oracle."""
        c = self._conn()
        try:
            yield c
        finally:
            self._release()

    # -- query builder: table and column names, not models; rows come back as dicts ----------------------------
    def select(self, *columns, **aggregates):
        """db.select("b.title", "a.name AS author", n=Count("*")).from_("books b") ... .all()"""
        return Select(self, None, columns, aggregates)

    def insert(self, table):
        """db.insert("tags").values({"name": "a"}, {"name": "b"}).on_conflict("name").execute()"""
        return Insert(self, table)

    def update(self, table):
        """db.update("books").set(price=F("price") * 2).where(author_id=1).execute()"""
        return Update(self, table)

    def delete(self, table):
        """db.delete("books").where(price__lt=1).execute()"""
        return Delete(self, table)

    def execute_raw(self, sql):
        c = self._conn()
        try:
            cur = c.cursor()
            cur.execute(sql)
            cur.close()
        finally:
            self._release()


def _dicts(res):
    if len(set(res.columns)) != len(res.columns):
        raise ValueError("two result columns are named alike: give them aliases (AS ...)")
    return [dict(zip(res.columns, r)) for r in res.rows]


def _is_disconnect(e):
    return isinstance(e, (OSError, ConnectionError)) or type(e).__name__ in ("OperationalError", "InterfaceError") and any(
        w in str(e).lower() for w in ("lost connection", "gone away", "closed", "broken pipe", "not connected",
                                      "communication link", "end-of-file"))


def _classify(msg, orig=None):
    m = msg.lower()
    if orig is not None and type(orig).__name__ == "IntegrityError" or any(w in m for w in (
            "unique", "duplicate", "foreign key", "violates", "not null", "not-null", "constraint", "cannot insert the value null")):
        return IntegrityError(msg)
    return DatabaseError(msg)


_QUOTED = re.compile(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")""")
_NAMED = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")  # :name, but not a PostgreSQL ::cast or Oracle's :1


_parsed = {}  # SQL text -> its parts, shared by every database: the same few statements run again and again


def _parse_named(sql):
    """SQL with :name parameters -> [(text, name or None)]. Quoted strings and identifiers are kept as they are."""
    out = []
    for part in _QUOTED.split(sql):
        if part[:1] in ("'", '"'):
            out.append((part, None))
            continue
        pos = 0
        for m in _NAMED.finditer(part):
            out.append((part[pos:m.start()], m.group(1)))
            pos = m.end()
        out.append((part[pos:], None))
    return out


class SQL:
    """SQL text with :name parameters. db.sql(...) makes a statement that can run; sql(...) makes a fragment for
    use inside a query or another statement."""
    __slots__ = ("text", "params", "db", "model")

    def __init__(self, text, params, db=None, model=None):
        self.text, self.params, self.db, self.model = text, params, db, model

    def _render(self, dia, add):
        """-> the SQL for this database; add(value) binds a value and returns its placeholder"""
        text, params = self.text, self.params
        if isinstance(text, dict):
            text = text.get(dia.name, text.get("*"))
            if text is None:
                raise ValueError("no SQL for %s" % dia.name)
        parts = _parsed.get(text)
        if parts is None:
            if len(_parsed) >= 512:
                _parsed.clear()
            parts = _parsed[text] = _parse_named(text)
        out, used = [], set()
        for chunk, name in parts:
            out.append(chunk)
            if name is None:
                continue
            if name not in params:
                raise ValueError("no value for :%s" % name)
            used.add(name)
            v = params[name]
            if isinstance(v, (SQL, Ident)):
                out.append(v._render(dia, add))
                continue
            items = v if isinstance(v, (list, tuple)) else (v,)
            if not items:
                raise ValueError(":%s is an empty list" % name)
            out.append(", ".join(add(x.pk if isinstance(x, Model) else x) for x in items))
        if len(used) != len(params):
            raise ValueError("%s not in the SQL" % ", ".join(sorted(":" + n for n in set(params) - used)))
        return "".join(out)

    def sql(self, db=None):
        """-> (SQL, params) as the database gets them"""
        db = db or self.db
        if db is None:
            raise TypeError("sql(...) is a fragment: a statement to run comes from db.sql(...)")
        args = []

        def add(v):
            args.append(v)
            return db.dialect.param(len(args))
        return self._render(db.dialect, add), args

    def _execute(self):
        sql, args = self.sql()
        return self.db._execute(sql, args)

    def as_(self, model):
        """rows as instances of this model: columns are matched to its fields by name, values converted as in
        any model query"""
        return SQL(self.text, self.params, self.db, model)

    def all(self):
        """-> every row: a dict each, or a model instance after .as_(Model)"""
        res = self._execute()
        if self.model is None:
            return _dicts(res)
        by_col = {f.column.lower(): f for f in self.model._meta.fields}
        try:
            fields = [by_col[c.lower()] for c in res.columns]
        except KeyError as e:
            raise ValueError("%s has no column %s" % (self.model.__name__, e)) from None
        return [_hydrate(self.model, self.db, [f.attr for f in fields], r, [f.to_python for f in fields])
                for r in res.rows]

    def __iter__(self):
        return iter(self.all())

    def first(self):
        """-> the first row, or None when there is none"""
        rows = self.all()
        return rows[0] if rows else None

    def one(self):
        """-> the only row. No row raises DoesNotExist, more than one MultipleObjectsReturned."""
        rows = self.all()
        if len(rows) != 1:
            raise (MultipleObjectsReturned if rows else DoesNotExist)("one(): the query returned %d rows" % len(rows))
        return rows[0]

    def scalar(self):
        """-> the only column of the first row (SELECT COUNT(*) ...), or None when there is no row"""
        res = self._execute()
        if len(res.columns) != 1:
            raise ValueError("scalar(): the query returns %d columns, not 1" % len(res.columns))
        return res.rows[0][0] if res.rows else None

    def run(self):
        """run a statement that returns no rows (UPDATE, INSERT, DELETE, DDL) -> the number of rows it changed"""
        return self._execute().rowcount

    def __repr__(self):
        return "sql(%r)" % (self.text,)


class Ident:
    """ident("books.title"): a table or column name that comes from a variable, checked and quoted"""
    __slots__ = ("name",)

    def __init__(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", name):
            raise ValueError("%r is not a table or column name" % (name,))
        self.name = name

    def _render(self, dia, add):
        return ".".join(dia.quote(p) for p in self.name.split("."))


def sql(text, **params):
    """a piece of SQL for use inside a query: Book.filter(sql("lower(title) = :t", t="go")),
    db.select("title", sql("row_number() OVER (ORDER BY price) AS n")), order_by(sql("random()"))"""
    return SQL(text, params)


def ident(name):
    """a checked, quoted name: db.sql("SELECT * FROM :t ORDER BY :c", t=ident(table), c=ident(column))"""
    return Ident(name)


def _db(db, model=None):
    """the database to use: the one given, else the one the model is bound to"""
    db = db or (model._meta.db if model is not None else None)
    if db is None:
        if model is None:
            raise RuntimeError("no database given")
        raise RuntimeError("%s is not bound to a database: call db.bind([%s])" % (model.__name__, model.__name__))
    return db


# =====================================================================================================
# fields
# =====================================================================================================
class Field:
    kind = "?"
    _counter = 0
    max_length = None   # type parameters some dialect mappings read; real values set by the field types
    max_digits, places = 12, 2
    tz = True
    big = False

    def __init__(self, null=False, default=_NOTSET, unique=False, index=False, primary_key=False, column=None):
        self.null, self.default, self.unique, self.index, self.primary_key = null, default, unique, index, primary_key
        self.column = column
        self.name = None
        self.model = None
        Field._counter += 1
        self._order = Field._counter

    def bind(self, model, name):
        self.model, self.name = model, name
        self.column = self.column or name
        self.attr = name

    def get_default(self):
        if self.default is _NOTSET:
            return None
        return self.default() if callable(self.default) else self.default

    def has_default(self):
        return self.default is not _NOTSET

    def to_python(self, v):
        return v

    def clean(self, v):
        """validate a value before saving -> cleaned value or raise ValueError"""
        return v

    def __repr__(self):
        return "<%s %s>" % (type(self).__name__, self.name)


class AutoField(Field):
    kind = "int"

    def __init__(self, big=False, **kw):
        super().__init__(primary_key=True, **kw)
        self.big = big

    def to_python(self, v):
        return v if v is None or type(v) is int else int(v)


class Int(Field):
    kind = "int"

    def to_python(self, v):
        return v if v is None or type(v) is int else int(v)

    def clean(self, v):
        if type(v) is bool or not isinstance(v, int):
            raise ValueError("must be an integer")
        return v


class BigInt(Int):
    kind = "bigint"


class Float(Field):
    kind = "float"

    def to_python(self, v):
        return v if v is None or type(v) is float else float(v)

    def clean(self, v):
        if type(v) is bool or not isinstance(v, (int, float, _decimal.Decimal)):
            raise ValueError("must be a number")
        return float(v)


class Decimal(Field):
    kind = "decimal"

    def __init__(self, max_digits=12, places=2, **kw):
        super().__init__(**kw)
        self.max_digits, self.places = max_digits, places

    def to_python(self, v):
        if v is None:
            return None
        d = v if type(v) is _decimal.Decimal else _decimal.Decimal(str(v))
        if d.is_finite() and d.as_tuple().exponent != -self.places:  # SQLite returns 12.5 for 12.50
            d = d.quantize(_decimal.Decimal(1).scaleb(-self.places))
        return d

    def clean(self, v):
        if type(v) is bool or not isinstance(v, (int, float, str, _decimal.Decimal)):
            raise ValueError("must be a decimal number")
        try:
            d = _decimal.Decimal(str(v))
        except _decimal.InvalidOperation:
            raise ValueError("must be a decimal number") from None
        if not d.is_finite():
            raise ValueError("must be finite")
        q = d.quantize(_decimal.Decimal(1).scaleb(-self.places), rounding=_decimal.ROUND_HALF_EVEN)
        if len(q.as_tuple().digits) > self.max_digits:
            raise ValueError("more than %d digits" % self.max_digits)
        return q


class Text(Field):
    kind = "text"

    def __init__(self, max_length=None, **kw):
        super().__init__(**kw)
        self.max_length = max_length

    def to_python(self, v):
        if v is None or type(v) is str:
            return v
        return v.read() if hasattr(v, "read") else str(v)  # Oracle CLOB

    def clean(self, v):
        if not isinstance(v, str):
            raise ValueError("must be a string")
        if self.max_length and len(v) > self.max_length:
            raise ValueError("longer than %d characters" % self.max_length)
        return v


class Bool(Field):
    kind = "bool"

    def to_python(self, v):
        return v if v is None or type(v) is bool else bool(v)

    def clean(self, v):
        if type(v) is not bool:
            raise ValueError("must be true or false")
        return v


def _parse_dt(v):
    if isinstance(v, str):
        return _dt.datetime.fromisoformat(v)
    return v


class DateTime(Field):
    kind = "datetime"

    def __init__(self, tz=True, auto_now=False, auto_now_add=False, **kw):
        super().__init__(**kw)
        self.tz, self.auto_now, self.auto_now_add = tz, auto_now, auto_now_add

    def to_python(self, v):
        if v is None:
            return None
        v = _parse_dt(v)
        if self.tz and isinstance(v, _dt.datetime):
            v = v.replace(tzinfo=_UTC) if v.tzinfo is None else v.astimezone(_UTC)
        return v

    def clean(self, v):
        if not isinstance(v, _dt.datetime):
            raise ValueError("must be a datetime")
        if self.tz and v.tzinfo is None:
            raise ValueError("must be timezone-aware (field has tz=True)")
        return v


class Date(Field):
    kind = "date"

    def to_python(self, v):
        if v is None or (type(v) is _dt.date):
            return v
        if isinstance(v, _dt.datetime):
            return v.date()  # Oracle DATE comes back as datetime
        return _dt.date.fromisoformat(v)

    def clean(self, v):
        if type(v) is not _dt.date:
            raise ValueError("must be a date")
        return v


class Time(Field):
    kind = "time"

    def to_python(self, v):
        if v is None or isinstance(v, _dt.time):
            return v
        if isinstance(v, _dt.timedelta):  # MySQL returns TIME as timedelta
            return (_dt.datetime.min + v).time()
        return _dt.time.fromisoformat(v)

    def clean(self, v):
        if not isinstance(v, _dt.time):
            raise ValueError("must be a time")
        return v


class JSON(Field):
    kind = "json"

    def to_python(self, v):
        if v is None or isinstance(v, (dict, list)):
            return v
        if hasattr(v, "read"):
            v = v.read()
        return _json.loads(v) if isinstance(v, (str, bytes)) else v

    def clean(self, v):
        try:
            _json.dumps(v)
        except (TypeError, ValueError):
            raise ValueError("must be JSON-serializable") from None
        return v


class Bytes(Field):
    kind = "bytes"

    def to_python(self, v):
        if v is None or type(v) is bytes:
            return v
        return v.read() if hasattr(v, "read") else bytes(v)

    def clean(self, v):
        if not isinstance(v, (bytes, bytearray, memoryview)):
            raise ValueError("must be bytes")
        return bytes(v)


class UUID(Field):
    kind = "uuid"

    def to_python(self, v):
        return v if v is None or type(v) is _uuid.UUID else _uuid.UUID(str(v))

    def clean(self, v):
        if isinstance(v, _uuid.UUID):
            return v
        try:
            return _uuid.UUID(str(v))
        except ValueError:
            raise ValueError("must be a UUID") from None


class ForeignKey(Field):
    """author = ForeignKey(Author, related_name="books", on_delete="CASCADE" | "SET NULL" | "RESTRICT")"""

    def __init__(self, to, related_name=None, on_delete="CASCADE", **kw):
        super().__init__(**kw)
        if on_delete not in ("CASCADE", "SET NULL", "RESTRICT", "NO ACTION"):
            raise ValueError("on_delete must be CASCADE, SET NULL, RESTRICT or NO ACTION")
        if on_delete == "SET NULL" and not self.null:
            raise ValueError("on_delete='SET NULL' needs null=True")
        self.to, self.related_name, self.on_delete = to, related_name, on_delete

    @property
    def kind(self):
        pk = self.target._meta.pk
        return ("bigint" if pk.big else "int") if isinstance(pk, AutoField) else pk.kind

    # the column type follows the target's primary key
    max_length = property(lambda self: self.target._meta.pk.max_length)
    max_digits = property(lambda self: self.target._meta.pk.max_digits)
    places = property(lambda self: self.target._meta.pk.places)
    tz = property(lambda self: self.target._meta.pk.tz)

    @property
    def target(self):
        if isinstance(self.to, str):
            self.to = Model._registry[self.to]
        return self.to

    def bind(self, model, name):
        super().bind(model, name)
        self.column = name + "_id"
        self.attr = name + "_id"
        setattr(model, name, _ForwardDescriptor(self))
        # reverse accessor on the target once it is known
        tgt = self.to if not isinstance(self.to, str) else None
        if tgt is not None:
            self._bind_reverse(tgt)
        else:
            Model._pending.append(self)

    def _bind_reverse(self, tgt):
        rel = self.related_name or self.model.__name__.lower() + "_set"
        if rel == "+":  # no reverse accessor (used by many-to-many link tables)
            return
        setattr(tgt, rel, _ReverseDescriptor(self))
        tgt._meta.reverse[rel] = self

    def to_python(self, v):
        return self.target._meta.pk.to_python(v)

    def clean(self, v):
        pk = self.target._meta.pk
        if isinstance(pk, AutoField):
            if type(v) is bool or not isinstance(v, int):
                raise ValueError("must reference a saved %s" % self.target.__name__)
            return v
        return pk.clean(v)


class ManyToMany:
    """tags = ManyToMany(Tag, related_name="books")  ->  book.tags.add(t), tag.books.all(), filter(tags__name=...)
    A link table "<table>_<name>" with two foreign keys (ON DELETE CASCADE) and a unique pair is created by migrate()."""

    def __init__(self, to, related_name=None, table=None):
        self.to, self.related_name, self.table = to, related_name, table
        self.owner = self.name = self._through = None

    @property
    def target(self):
        if isinstance(self.to, str):
            self.to = Model._registry[self.to]
        return self.to

    def bind(self, owner, name):
        self.owner, self.name = owner, name
        owner._meta.m2m[name] = self
        setattr(owner, name, _M2MDescriptor(self, True))
        if isinstance(self.to, str) and self.to not in Model._registry:
            Model._pending_m2m.append(self)
        else:
            self._bind_reverse()

    def _bind_reverse(self):
        rel = self.related_name or self.owner.__name__.lower() + "_set"
        self.reverse_name = rel
        setattr(self.target, rel, _M2MDescriptor(self, False))
        self.target._meta.m2m_reverse[rel] = self

    @property
    def through(self):
        """the link-table model, built on first use"""
        if self._through is None:
            o, t = self.owner, self.target
            a, b = o.__name__.lower(), t.__name__.lower()
            if a == b:
                a, b = "from_" + a, "to_" + b
            attrs = {"__table__": self.table or "%s_%s" % (o._meta.table, self.name),
                     a: ForeignKey(o, related_name="+", on_delete="CASCADE"),
                     b: ForeignKey(t, related_name="+", on_delete="CASCADE"),
                     "__unique_together__": [(a, b)]}
            self._through = type("%s_%s" % (o.__name__, self.name), (Model,), attrs)
            self.src, self.dst = self._through._meta.by_name[a], self._through._meta.by_name[b]
        return self._through


class _M2MDescriptor:
    def __init__(self, m, forward):
        self.m, self.forward = m, forward

    def __get__(self, obj, owner):
        if obj is None:
            return self
        m = self.m
        m.through  # build the link model so src/dst exist
        other = m.target if self.forward else m.owner
        path = m.reverse_name if self.forward else m.name
        qs = M2MQuerySet(other, obj._db)
        qs._q = Q(**{path: obj.pk})
        qs._link = (m, self.forward, obj)
        pre = obj.__dict__.get("_prefetch", {}).get(m.name if self.forward else m.reverse_name)
        if pre is not None:
            qs._cache = pre
        return qs

    def __set__(self, obj, value):
        raise AttributeError("use .set([...]) to replace many-to-many links")


class _ForwardDescriptor:
    """book.author -> Author (loaded once, cached); book.author = a sets author_id"""

    def __init__(self, f):
        self.f = f

    def __get__(self, obj, owner):
        if obj is None:
            return self.f
        cache = obj.__dict__.setdefault("_cache", {})
        name = self.f.name
        if name not in cache:
            fk = obj.__dict__.get(self.f.attr)
            cache[name] = None if fk is None else QuerySet(self.f.target, obj._db).get(
                **{self.f.target._meta.pk.name: fk})
        return cache[name]

    def __set__(self, obj, value):
        if value is not None and not isinstance(value, self.f.target):
            raise TypeError("%s must be a %s instance" % (self.f.name, self.f.target.__name__))
        if value is not None and value.pk is None:
            raise ValueError("save the %s before assigning it" % self.f.target.__name__)
        obj.__dict__[self.f.attr] = None if value is None else value.pk
        obj.__dict__.setdefault("_cache", {})[self.f.name] = value


class _ReverseDescriptor:
    """author.books -> QuerySet of books whose author is this author (prefetched results are reused)"""

    def __init__(self, f):
        self.f = f

    def __get__(self, obj, owner):
        if obj is None:
            return self
        qs = QuerySet(self.f.model, obj._db).filter(**{self.f.attr: obj.pk})
        qs._related = (self.f, obj)
        pre = obj.__dict__.get("_prefetch", {}).get(self.f.related_name or self.f.model.__name__.lower() + "_set")
        if pre is not None:
            qs._cache = pre
        return qs


# =====================================================================================================
# models
# =====================================================================================================
class _Meta:
    def __init__(self, model, table):
        self.model, self.table = model, table
        self.fields = []        # all fields, pk first
        self.by_name = {}       # attribute name -> field (FK by both "author" and "author_id")
        self.pk = None
        self.reverse = {}       # reverse FK accessor name -> FK field on the child model
        self.m2m = {}           # many-to-many field name -> ManyToMany (this model owns it)
        self.m2m_reverse = {}   # reverse many-to-many accessor name -> ManyToMany (owned by the other model)
        self.unique_together = ()
        self.db = None          # the Database this model is bound to (Database.bind)


def _snake_plural(name):
    s = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    return s + ("es" if s.endswith(("s", "x", "z", "ch", "sh")) else "s")


class Model:
    _registry = {}
    _pending = []
    _pending_m2m = []
    _meta = None

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        meta = cls._meta = _Meta(cls, cls.__dict__.get("__table__") or _snake_plural(cls.__name__))
        meta.unique_together = tuple(tuple(x) for x in cls.__dict__.get("__unique_together__", ()))
        declared = sorted(((k, v) for k, v in cls.__dict__.items() if isinstance(v, Field)), key=lambda kv: kv[1]._order)
        m2ms = [(k, v) for k, v in cls.__dict__.items() if isinstance(v, ManyToMany)]
        pk = next((f for _, f in declared if f.primary_key), None)
        if pk is None:
            pk = AutoField()
            pk.bind(cls, "id")
            meta.fields.append(pk)
        for name, f in declared:
            f.bind(cls, name)
            meta.fields.append(f)
        meta.fields.sort(key=lambda f: (not f.primary_key, f._order))
        meta.pk = next(f for f in meta.fields if f.primary_key)
        if not isinstance(meta.pk, AutoField):
            meta.pk.big = False
        if isinstance(meta.pk, ForeignKey):
            raise TypeError("a ForeignKey cannot be the primary key")
        for f in meta.fields:
            meta.by_name[f.name] = f
            meta.by_name[f.attr] = f
        meta.columns = [f.column for f in meta.fields]
        meta.attrs = [f.attr for f in meta.fields]
        cls.DoesNotExist = type("DoesNotExist", (DoesNotExist,), {"__qualname__": cls.__name__ + ".DoesNotExist"})
        cls.MultipleObjectsReturned = type("MultipleObjectsReturned", (MultipleObjectsReturned,), {})
        Model._registry[cls.__name__] = cls
        for name, m in m2ms:
            m.bind(cls, name)
        for f in list(Model._pending):  # string references to this model can resolve now
            if f.to == cls.__name__:
                f.to = cls
                f._bind_reverse(cls)
                Model._pending.remove(f)
        for m in list(Model._pending_m2m):
            if m.to == cls.__name__:
                m.to = cls
                m._bind_reverse()
                Model._pending_m2m.remove(m)

    def __init__(self, **kw):
        d = self.__dict__
        d["_db"] = None
        d["_saved"] = False
        meta = self._meta
        for f in meta.fields:
            if f.name in kw:
                v = kw.pop(f.name)
                if isinstance(f, ForeignKey) and isinstance(v, Model):
                    setattr(self, f.name, v)  # instance: descriptor sets <name>_id
                    continue
                d[f.attr] = v
            elif f.attr in kw:
                d[f.attr] = kw.pop(f.attr)
            else:
                d[f.attr] = f.get_default()
        if kw:
            raise TypeError("%s has no field(s) %s" % (type(self).__name__, ", ".join(sorted(kw))))

    @property
    def pk(self):
        return self.__dict__.get(self._meta.pk.attr)

    def __repr__(self):
        return "<%s %s=%r>" % (type(self).__name__, self._meta.pk.name, self.pk)

    def __eq__(self, other):
        return type(other) is type(self) and self.pk is not None and other.pk == self.pk

    def __hash__(self):
        return hash((type(self), self.pk))

    def to_dict(self):
        d = self.__dict__
        return {a: d.get(a) for a in self._meta.attrs}

    as_dict = to_dict

    def full_clean(self):
        errors = {}
        d = self.__dict__
        for f in self._meta.fields:
            v = d.get(f.attr)
            if v is None:
                if not f.null and not isinstance(f, AutoField):
                    errors[f.name] = "is required"
                continue
            try:
                d[f.attr] = f.clean(v)
            except ValueError as e:
                errors[f.name] = str(e)
        if errors:
            raise ValidationError(errors)

    def _fill_auto(self):
        now = _dt.datetime.now(_UTC)
        for f in self._meta.fields:
            if isinstance(f, DateTime) and (f.auto_now or (f.auto_now_add and not self._saved)):
                self.__dict__[f.attr] = now if f.tz else now.replace(tzinfo=None)

    def save(self, db=None, update_fields=None):
        db = _db(db or self._db, type(self))
        meta = self._meta
        d = self.__dict__
        self._fill_auto()
        self.full_clean()
        if self._saved and self.pk is not None:
            fields = [f for f in meta.fields if not f.primary_key and (update_fields is None or f.name in update_fields
                                                                          or f.attr in update_fields)]
            QuerySet(meta.model, db).filter(**{meta.pk.name: self.pk})._update_values(
                {f: d[f.attr] for f in fields})
        else:
            _insert(db, meta, [self])
        d["_db"] = db
        d["_saved"] = True
        return self

    def delete(self, db=None):
        if self.pk is None:
            raise ValueError("cannot delete an unsaved %s" % type(self).__name__)
        QuerySet(self._meta.model, _db(db or self._db, type(self))).filter(**{self._meta.pk.name: self.pk}).delete()
        self.__dict__["_saved"] = False

    def refresh(self):
        fresh = QuerySet(self._meta.model, self._db).get(**{self._meta.pk.name: self.pk})
        self.__dict__.update({k: v for k, v in fresh.__dict__.items() if not k.startswith("_")})
        self.__dict__.pop("_cache", None)
        return self


class _ClassQuery:
    """Book.filter(...), Book.get(...): a query set method, called on the model class. An instance refuses it:
    book.filter(...) would read as if it were about that one row."""
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __get__(self, obj, owner):
        if obj is not None:
            raise AttributeError("%s() is called on the class: %s.%s(...)" % (self.name, owner.__name__, self.name))
        return getattr(QuerySet(owner), self.name)


# update() and delete() stay on query sets: Book.filter(...).update(...), Book.all().delete()
for _name in ("all", "filter", "exclude", "order_by", "distinct", "limit", "offset", "select_related",
              "prefetch_related", "annotate", "values", "values_list", "using", "get", "first", "count", "exists",
              "aggregate", "create", "bulk_create", "get_or_create", "upsert"):
    setattr(Model, _name, _ClassQuery(_name))


def _hydrate(model, db, cols, row, conv):
    obj = model.__new__(model)
    d = obj.__dict__
    if conv is None:  # driver already returned every value as the right type
        d.update(zip(cols, row))
    else:
        for attr, c, v in zip(cols, conv, row):
            d[attr] = c(v) if (c is not None and v is not None) else v
    d["_db"] = db
    d["_saved"] = True
    return obj


def _converters(meta, dia):
    """per (model, dialect): None if no value needs converting, else a list with None for pass-through fields"""
    key = ("conv", meta)
    c = dia._qc.get(key, False)
    if c is False:
        c = [None if f.kind in dia.native and not (f.kind == "decimal" and dia.name != "postgresql") else f.to_python
             for f in meta.fields]
        c = dia._qc[key] = None if all(x is None for x in c) else c
    return c


def _insert(db, meta, objs):
    """insert objects, filling their primary keys (and any server values) back in"""
    dia = db.dialect
    table = dia.quote(meta.table)
    pk = meta.pk
    for obj in objs:
        d = obj.__dict__
        fields = [f for f in meta.fields if not (isinstance(f, AutoField) and d.get(f.attr) is None)]
        cols = [dia.quote(f.column) for f in fields]
        params = [dia.to_db(f, d.get(f.attr)) for f in fields]
        ph = [dia.param(i + 1) for i in range(len(params))]
        ret = dia.quote(pk.column)
        if dia.name in ("postgresql", "sqlite", "mssql"):
            sql = dia.concat_insert_returning(table, cols, ph, ret) if cols else dia.insert_default_values(table, ret)
            res = db._execute(sql, params)
            d[pk.attr] = pk.to_python(res.rows[0][0])
        elif dia.name == "mysql":
            sql = ("INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(cols), ", ".join(ph))) if cols else \
                dia.insert_default_values(table, None)
            res = db._execute(sql, params)
            if d.get(pk.attr) is None:
                d[pk.attr] = res.lastrowid
        else:  # oracle: insert, then read the key back through ROWID
            sql = "INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(cols), ", ".join(ph))
            res = db._execute(sql, params)
            if d.get(pk.attr) is None:
                d[pk.attr] = pk.to_python(db._execute("SELECT %s FROM %s WHERE ROWID = :1" % (ret, table),
                                                     [res.lastrowid]).rows[0][0])
        d["_db"] = db
        d["_saved"] = True


# =====================================================================================================
# expressions
# =====================================================================================================
class Q:
    """Q(a=1, b__gt=2) | ~Q(c=3)"""

    def __init__(self, *children, _op="AND", _neg=False, **kw):
        self.children = list(children) + sorted(kw.items())
        self.op, self.neg = _op, _neg

    def __and__(self, other):
        return Q(self, other, _op="AND")

    def __or__(self, other):
        return Q(self, other, _op="OR")

    def __invert__(self):
        return Q(self, _neg=True)


class Expr:
    def __init__(self, op, lhs, rhs):
        self.op, self.lhs, self.rhs = op, lhs, rhs

    def _bin(op):
        def f(self, other):
            return Expr(op, self, other)

        def r(self, other):
            return Expr(op, other, self)
        return f, r

    __add__, __radd__ = _bin("+")
    __sub__, __rsub__ = _bin("-")
    __mul__, __rmul__ = _bin("*")
    __truediv__, __rtruediv__ = _bin("/")


class F(Expr):
    """F("price") refers to a column: update(price=F("price") * 2), filter(sale__lt=F("price"))"""

    def __init__(self, path):
        self.path = path


class Agg:
    fn = "?"

    def __init__(self, path, distinct=False):
        self.path, self.distinct = path, distinct


class Count(Agg):
    fn = "COUNT"


class Sum(Agg):
    fn = "SUM"


class Avg(Agg):
    fn = "AVG"


class Min(Agg):
    fn = "MIN"


class Max(Agg):
    fn = "MAX"


_LOOKUPS = {"exact", "iexact", "ne", "gt", "gte", "lt", "lte", "in", "contains", "icontains", "startswith",
            "istartswith", "endswith", "iendswith", "isnull", "range"}
_OPS = {"exact": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


def _like_escape(s):
    return s.replace("!", "!!").replace("%", "!%").replace("_", "!_")


def _agg_value(a, v, comp):
    """normalize an aggregate result to the same Python type on every database"""
    if v is None:
        return None if a.fn != "COUNT" else 0
    if a.fn == "COUNT":
        return int(v)
    if a.path == "*":
        return v
    f = comp.resolve(a.path, allow_lookup=False)[1]
    if a.fn == "AVG":  # rounded to 10 places, trailing zeros dropped: identical across databases
        return _decimal.Decimal(str(v)).quantize(_decimal.Decimal("1e-10")).normalize() if f.kind == "decimal" \
            else float(v)
    return f.to_python(v)


class _Compiler:
    """builds SQL for one query: aliases, joins along foreign keys, bound parameters"""

    def __init__(self, model, db, alias="t0", annotations=None):
        self.model, self.db, self.dia = model, db, db.dialect
        self.params = []
        self.base = alias
        self.joins = {}   # path tuple -> (alias, model)
        self.join_sql = []
        self.multi = False  # a join to a "many" side happened: rows may repeat
        self.annotations = annotations or {}  # annotation name -> aggregate SQL

    def p(self, v):
        self.params.append(v)
        return self.dia.param(len(self.params))

    def col(self, alias, field):
        return self.dia.qcol(alias, field.column)

    def resolve(self, path, allow_lookup=True):
        """'author__name__icontains' -> (sql column, field, lookup)"""
        parts = path.split("__")
        lookup = "exact"
        if allow_lookup and len(parts) > 1 and parts[-1] in _LOOKUPS:
            lookup = parts.pop()
        model, alias = self.model, self.base
        for i, name in enumerate(parts):
            last = i == len(parts) - 1
            f = model._meta.by_name.get(name)
            if f is None:
                if name in model._meta.reverse or name in model._meta.m2m or name in model._meta.m2m_reverse:
                    alias, model = self.join(parts[:i + 1])
                    if last:  # filter(books=b) / Count("books"): the related row's primary key
                        return self.col(alias, model._meta.pk), model._meta.pk, lookup
                    continue
                raise ValueError("%s has no field %r (in %r)" % (model.__name__, name, path))
            if isinstance(f, ForeignKey) and not last:
                if i == len(parts) - 2 and parts[-1] == f.target._meta.pk.name:
                    return self.col(alias, f), f, lookup  # author__id: the local author_id column, no join
                alias, model = self.join(parts[:i + 1])
                continue
            if not last:
                raise ValueError("%r is not a relation (in %r)" % (name, path))
            return self.col(alias, f), f, lookup
        raise ValueError("bad field path %r" % path)

    def join(self, parts):
        """LEFT JOIN along foreign keys named by parts -> (alias, model) of the last one"""
        model, alias = self.model, self.base
        q = self.dia.quote
        for i, name in enumerate(parts):
            key = tuple(parts[:i + 1])
            if key not in self.joins:
                if alias is None:
                    raise ValueError("lookups across relations are not allowed here (%r)" % "__".join(parts))
                meta = model._meta
                f = meta.by_name.get(name)
                a = "t%d" % (len(self.join_sql) + 1)
                if isinstance(f, ForeignKey):            # many-to-one: at most one row
                    tgt = f.target
                    self.join_sql.append("LEFT JOIN %s %s ON %s = %s" % (
                        q(tgt._meta.table), a, self.col(alias, f), self.col(a, tgt._meta.pk)))
                elif name in meta.reverse:               # one-to-many: author -> books
                    rf = meta.reverse[name]
                    tgt = rf.model
                    self.join_sql.append("LEFT JOIN %s %s ON %s = %s" % (
                        q(tgt._meta.table), a, self.col(a, rf), self.col(alias, meta.pk)))
                    self.multi = True
                elif name in meta.m2m or name in meta.m2m_reverse:  # many-to-many through the link table
                    m = meta.m2m.get(name) or meta.m2m_reverse[name]
                    forward = name in meta.m2m
                    th = m.through._meta
                    near, far = (m.src, m.dst) if forward else (m.dst, m.src)
                    tgt = m.target if forward else m.owner
                    self.join_sql.append("LEFT JOIN %s %s ON %s = %s" % (
                        q(th.table), a, self.col(a, near), self.col(alias, meta.pk)))
                    b = "t%d" % (len(self.join_sql) + 1)
                    self.join_sql.append("LEFT JOIN %s %s ON %s = %s" % (
                        q(tgt._meta.table), b, self.col(b, tgt._meta.pk), self.col(a, far)))
                    a = b
                    self.multi = True
                else:
                    raise ValueError("%r is not a relation on %s" % (name, model.__name__))
                self.joins[key] = (a, tgt)
            alias, model = self.joins[key]
        return alias, model

    def value(self, v, field):
        if isinstance(v, Expr):
            return self.expr(v)
        if isinstance(v, Model):
            v = v.pk
        return self.p(self.dia.to_db(field, v) if field is not None else v)

    def expr(self, e):
        if isinstance(e, F):
            return self.resolve(e.path, allow_lookup=False)[0]
        if isinstance(e, Expr):
            return "(%s %s %s)" % (self._operand(e.lhs), e.op, self._operand(e.rhs))
        return self.p(e)

    def _operand(self, x):
        return self.expr(x) if isinstance(x, Expr) else self.p(x)

    def where(self, q):
        parts = []
        for ch in q.children:
            if isinstance(ch, Q):
                sql = self.where(ch)
            elif isinstance(ch, SQL):
                sql = "(%s)" % ch._render(self.dia, self.p)
            else:
                sql = self.condition(*ch)
            if sql:
                parts.append(sql)
        if not parts:
            sql = ""
        else:
            sql = parts[0] if len(parts) == 1 else "(" + (" %s " % q.op).join(parts) + ")"
        if q.neg:
            return "NOT (%s)" % (sql or "1=1")
        return sql

    def condition(self, path, v):
        head, _, rest = path.partition("__")
        if head in self.annotations:  # HAVING on an aggregate: n__gt=2
            col, f, lk = self.annotations[head], None, rest or "exact"
            if lk not in _OPS and lk not in ("in", "range", "isnull"):
                raise ValueError("lookup %r is not supported on annotation %r" % (lk, head))
        else:
            col, f, lk = self.resolve(path)
        if isinstance(v, Model):
            v = v.pk
        if lk == "isnull":
            return "%s IS %sNULL" % (col, "" if v else "NOT ")
        if v is None and lk in ("exact", "ne"):
            return "%s IS %sNULL" % (col, "" if lk == "exact" else "NOT ")
        if lk in _OPS:
            return "%s %s %s" % (col, _OPS[lk], self.value(v, f))
        if lk == "in":
            vals = [x.pk if isinstance(x, Model) else x for x in v]
            if not vals:
                return self.dia.empty_false()
            return "%s IN (%s)" % (col, ", ".join(self.value(x, f) for x in vals))
        if lk == "range":
            lo, hi = v
            return "%s BETWEEN %s AND %s" % (col, self.value(lo, f), self.value(hi, f))
        if lk == "iexact":
            return "LOWER(%s) = LOWER(%s)" % (col, self.p(v))
        if not isinstance(v, str):
            raise ValueError("%s lookup needs a string" % lk)
        pat = {"contains": "%%%s%%", "icontains": "%%%s%%", "startswith": "%s%%", "istartswith": "%s%%",
               "endswith": "%%%s", "iendswith": "%%%s"}[lk] % _like_escape(v)
        return self.dia.like(col, self.p(pat), lk.startswith("i"))

    def order(self, keys):
        out = []
        for k in keys:
            if isinstance(k, SQL):
                out.append(k._render(self.dia, self.p))
                continue
            desc = k.startswith("-")
            name = k.lstrip("-")
            col = self.annotations[name] if name in self.annotations else self.resolve(name, allow_lookup=False)[0]
            out.append(col + (" DESC" if desc else ""))
        return out

    def agg(self, a):
        c = "*" if a.path == "*" else self.resolve(a.path, allow_lookup=False)[0]
        return "%s(%s%s)" % (a.fn, "DISTINCT " if a.distinct else "", c)


_PLAIN = frozenset({int, float, str, bool, bytes, _decimal.Decimal, _dt.datetime, _dt.date, _dt.time, _uuid.UUID})
_NOQ = Q()  # the empty filter of every new queryset (a Q is never changed once made)


def _shape(q, leaves):
    """-> a hashable key for the structure of a Q tree, its (path, value) pairs appended to leaves.
    None if a value decides the SQL itself (None -> IS NULL, a list -> IN (...), a model, an expression)."""
    key = [q.op, q.neg]
    for ch in q.children:
        if isinstance(ch, Q):
            k = _shape(ch, leaves)
            if k is None:
                return None
        elif isinstance(ch, SQL):
            return None
        else:
            if type(ch[1]) not in _PLAIN:
                return None
            k = ch[0]
            leaves.append(ch)
        key.append(k)
    return tuple(key)


# =====================================================================================================
# QuerySet
# =====================================================================================================
class QuerySet:
    def __init__(self, model, db=None):
        self.model = model
        self._dbobj = db
        self._q = _NOQ
        self._order = ()
        self._limit = None
        self._offset = 0
        self._select_related = ()
        self._prefetch = ()
        self._values = None
        self._flat = False
        self._distinct = False
        self._cache = None
        self._related = None
        self._annotations = {}
        self._having = _NOQ

    @property
    def db(self):
        return _db(self._dbobj, self.model)

    def _clone(self, **kw):
        qs = type(self).__new__(type(self))
        qs.__dict__.update(self.__dict__)
        qs._cache = None
        qs.__dict__.update(kw)
        return qs

    # -- chaining ---------------------------------------------------------------
    def using(self, db):
        return self._clone(_dbobj=db)

    def all(self):
        return self._clone()

    def filter(self, *qs, **kw):
        having = self._annotations and {k: v for k, v in kw.items() if k.split("__")[0] in self._annotations}
        if having:
            kw = {k: v for k, v in kw.items() if k not in having}
            return self._clone(_q=Q(self._q, *qs, **kw) if (qs or kw) else self._q,
                               _having=Q(self._having, **having))
        return self._clone(_q=Q(self._q, *qs, **kw) if (qs or kw) else self._q)

    def annotate(self, **aggs):
        """Author.annotate(n=Count("books")).filter(n__gt=1).order_by("-n")
        Book.values("author__name").annotate(total=Sum("price"))   -> GROUP BY author name"""
        for k, a in aggs.items():
            if not isinstance(a, Agg):
                raise TypeError("annotate() values must be Count/Sum/Avg/Min/Max")
            if k in self.model._meta.by_name:
                raise ValueError("annotation %r clashes with a field" % k)
        return self._clone(_annotations=dict(self._annotations, **aggs))

    def exclude(self, *qs, **kw):
        return self._clone(_q=Q(self._q, ~Q(*qs, **kw)))

    def order_by(self, *keys):
        return self._clone(_order=keys)

    def distinct(self):
        return self._clone(_distinct=True)

    def limit(self, n):
        return self._clone(_limit=int(n))

    def offset(self, n):
        return self._clone(_offset=int(n))

    def select_related(self, *paths):
        return self._clone(_select_related=self._select_related + paths)

    def prefetch_related(self, *names):
        return self._clone(_prefetch=self._prefetch + names)

    def values(self, *paths):
        return self._clone(_values=paths or tuple(f.attr for f in self.model._meta.fields), _flat=False)

    def values_list(self, *paths, flat=False):
        if flat and len(paths) != 1:
            raise ValueError("flat=True needs exactly one field")
        qs = self._clone(_values=paths, _flat="flat" if flat else "tuple")
        return qs

    def __getitem__(self, k):
        if isinstance(k, slice):
            if k.step not in (None, 1) or (k.start or 0) < 0 or (k.stop is not None and k.stop < 0):
                raise ValueError("only non-negative slices without step")
            start = self._offset + (k.start or 0)
            limit = None if k.stop is None else max(0, k.stop - (k.start or 0))
            if self._limit is not None:
                limit = self._limit if limit is None else min(limit, self._limit - (k.start or 0))
            return self._clone(_offset=start, _limit=limit)
        if self._cache is not None:
            return self._cache[k]
        r = self[k:k + 1]._fetch()
        if not r:
            raise IndexError("query returned no row at index %d" % k)
        return r[0]

    # -- SQL ----------------------------------------------------------------------
    def _select_sql(self, comp, columns_sql, group=None):
        dia = self.db.dialect
        where = comp.where(self._q)
        sql_cols = list(columns_sql)
        if self._annotations:
            for name, a in self._annotations.items():
                sql_cols.append(comp.annotations[name])
        having = comp.where(self._having) if self._annotations else ""
        order = comp.order(self._order)
        sql = "SELECT %s%s FROM %s %s" % ("DISTINCT " if self._distinct else "", ", ".join(sql_cols),
                                          dia.quote(self.model._meta.table), comp.base)
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        if self._annotations:
            sql += " GROUP BY " + ", ".join(group if group is not None else columns_sql)
        if having:
            sql += " HAVING " + having
        if order:
            sql += " ORDER BY " + ", ".join(order)
        return dia.limit(sql, self._limit, self._offset, bool(order))

    def _compiler(self):
        comp = _Compiler(self.model, self.db)
        for name, a in self._annotations.items():
            comp.annotations[name] = comp.agg(a)
        return comp

    def sql(self):
        """-> (SQL, params) this queryset would run (for debugging and tests)"""
        comp = self._compiler()
        cols, _ = self._columns(comp)
        return self._select_sql(comp, cols), comp.params

    def _columns(self, comp):
        meta = self.model._meta
        if self._values is not None:
            cols = []
            fields = []
            for path in self._values:
                c, f, _ = comp.resolve(path, allow_lookup=False)
                cols.append(c)
                fields.append(f)
            return cols, fields
        key = (self.model, comp.base)  # by model, not table: a table frozen in a migration has other columns
        cols = comp.dia._qc.get(key)
        if cols is None:
            cols = comp.dia._qc[key] = [comp.col(comp.base, f) for f in meta.fields]
        cols = list(cols)
        for path in self._select_related:
            parts = path.split("__")
            for i in range(len(parts)):
                alias, m = comp.join(parts[:i + 1])
                cols += [comp.col(alias, tf) for tf in m._meta.fields]
        return cols, None

    def _fetch(self):
        if self._cache is not None:
            return self._cache
        db = self.db
        dia = db.dialect
        # Queries of one shape (same lookups, order and slice; only the compared values differ) share their SQL.
        key = hit = None
        if not self._annotations:
            leaves = []
            key = _shape(self._q, leaves)
            if key is not None:
                key = (type(self), self.model, key, self._order, self._limit, self._offset, self._distinct,
                       self._select_related, self._values and tuple(self._values))
                hit = dia._sql.get(key)
        if hit:
            sql, fields, cols, vfields = hit
            res = db._execute(sql, [dia.to_db(f, ch[1]) for f, ch in zip(fields, leaves)])
        else:
            comp = self._compiler()
            cols, vfields = self._columns(comp)
            sql = self._select_sql(comp, cols)
            if key is not None and hit is None:
                found = [comp.resolve(ch[0]) for ch in leaves]
                if len(dia._sql) >= 512:  # every distinct LIMIT and OFFSET is a shape of its own
                    dia._sql.clear()
                # only plain comparisons bind their value unchanged; LIKE patterns, IN and IS NULL do not
                dia._sql[key] = all(lk in _OPS for _, _, lk in found) and (sql, [f for _, f, _ in found], cols, vfields)
            res = db._execute(sql, comp.params)
        meta = self.model._meta
        anns = list(self._annotations.items())
        if anns:  # aggregate columns come last: normalize their types the same way aggregate() does
            k = len(cols)
            for r in res.rows:
                r[k:] = [_agg_value(a, v, comp) for (_, a), v in zip(anns, r[k:])]
        if self._values is not None:
            convs = [f.to_python for f in vfields] + [lambda v: v] * len(anns)
            rows = [[c(v) if v is not None else None for c, v in zip(convs, r)] for r in res.rows]
            if self._flat == "flat":
                out = [r[0] for r in rows]
            elif self._flat == "tuple":
                out = [tuple(r) for r in rows]
            else:
                keys = list(self._values) + [n for n, _ in anns]
                out = [dict(zip(keys, r)) for r in rows]
            self._cache = out
            return out
        attrs = meta.attrs
        convs = _converters(meta, db.dialect)
        n = len(attrs)
        out = []
        model = self.model
        plain = not self._select_related and not anns  # the common case: nothing per row but the object itself
        for r in () if plain else res.rows:
            obj = _hydrate(model, db, attrs, r, convs)
            off = n
            parent = obj
            for path in self._select_related:  # nested objects from the joined columns
                parent, m = obj, self.model
                for name in path.split("__"):
                    f = m._meta.by_name[name]
                    m = f.target
                    tm = m._meta
                    k = len(tm.fields)
                    chunk = r[off:off + k]
                    off += k
                    child = None if chunk[0] is None else _hydrate(m, db, tm.attrs, chunk, _converters(tm, db.dialect))
                    parent.__dict__.setdefault("_cache", {})[f.name] = child
                    if child is None:
                        break
                    parent = child
            if anns:
                obj.__dict__.update(zip((n for n, _ in anns), r[len(cols):]))
            out.append(obj)
        if plain:
            out = [_hydrate(model, db, attrs, r, convs) for r in res.rows]
        if self._prefetch and out:
            self._do_prefetch(out)
        self._cache = out
        return out

    def _do_prefetch(self, objs):
        meta = self.model._meta
        for name in self._prefetch:
            f = meta.by_name.get(name)
            if isinstance(f, ForeignKey):  # forward: one query for all referenced objects
                ids = sorted({o.__dict__[f.attr] for o in objs if o.__dict__.get(f.attr) is not None})
                found = {t.pk: t for t in QuerySet(f.target, self._dbobj).filter(
                    **{f.target._meta.pk.name + "__in": ids})} if ids else {}
                for o in objs:
                    o.__dict__.setdefault("_cache", {})[f.name] = found.get(o.__dict__.get(f.attr))
            elif name in meta.reverse:  # reverse: one query for all children
                rf = meta.reverse[name]
                groups = {o.pk: [] for o in objs}
                for child in QuerySet(rf.model, self._dbobj).filter(**{rf.attr + "__in": list(groups)}).order_by(
                        rf.model._meta.pk.name):
                    groups[child.__dict__[rf.attr]].append(child)
                for o in objs:
                    o.__dict__.setdefault("_prefetch", {})[name] = groups[o.pk]
            elif name in meta.m2m or name in meta.m2m_reverse:  # one query through the link table
                m = meta.m2m.get(name) or meta.m2m_reverse[name]
                th = m.through
                near, far = (m.src, m.dst) if name in meta.m2m else (m.dst, m.src)
                groups = {o.pk: [] for o in objs}
                links = QuerySet(th, self._dbobj).filter(**{near.attr + "__in": list(groups)}).select_related(
                    far.name).order_by(th._meta.pk.name)
                for link in links:
                    groups[link.__dict__[near.attr]].append(link.__dict__["_cache"][far.name])
                for o in objs:
                    o.__dict__.setdefault("_prefetch", {})[name] = groups[o.pk]
            else:
                raise ValueError("prefetch_related(%r): no such relation on %s" % (name, self.model.__name__))

    # -- evaluation -----------------------------------------------------------------
    def __iter__(self):
        return iter(self._fetch())

    def __len__(self):
        return len(self._fetch())

    def __bool__(self):
        return bool(self._fetch())

    def __repr__(self):
        return "<QuerySet %r>" % (self._fetch()[:20],)

    def count(self):
        if self._cache is not None:
            return len(self._cache)
        if self._limit is not None or self._offset or self._distinct:
            return len(self._fetch())
        dia = self.db.dialect
        if self._annotations:  # count the groups
            comp = self._compiler()
            cols, _ = self._clone(_select_related=())._columns(comp)
            inner = self._clone(_order=())._select_sql(comp, cols)
            return int(self.db._execute("SELECT COUNT(*) FROM (%s) sub" % inner, comp.params).rows[0][0])
        comp = _Compiler(self.model, self.db)
        where = comp.where(self._q)
        what = "COUNT(*)"
        if comp.multi:  # joined to a "many" side: count each row of this model once
            what = "COUNT(DISTINCT %s)" % comp.col(comp.base, self.model._meta.pk)
        sql = "SELECT %s FROM %s %s" % (what, dia.quote(self.model._meta.table), comp.base)
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        return int(self.db._execute(sql, comp.params).rows[0][0])

    def exists(self):
        if self._cache is not None:
            return bool(self._cache)
        return bool(self._clone(_limit=1, _values=(self.model._meta.pk.name,), _flat="flat")._fetch())

    def first(self):
        qs = self if self._order else self.order_by(self.model._meta.pk.name)
        r = qs[:1]._fetch()
        return r[0] if r else None

    def get(self, *qs, **kw):
        r = self.filter(*qs, **kw)._clone(_limit=2, _offset=self._offset)._fetch()
        if not r:
            raise self.model.DoesNotExist("%s matching query does not exist" % self.model.__name__)
        if len(r) > 1:
            raise self.model.MultipleObjectsReturned("get() returned more than one %s" % self.model.__name__)
        return r[0]

    def aggregate(self, **aggs):
        comp = _Compiler(self.model, self.db)
        cols = []
        for name, a in aggs.items():
            if not isinstance(a, Agg):
                raise TypeError("aggregate values must be Count/Sum/Avg/Min/Max")
            cols.append(comp.agg(a))
        where = comp.where(self._q)
        dia = self.db.dialect
        sql = "SELECT %s FROM %s %s" % (", ".join(cols), dia.quote(self.model._meta.table), comp.base)
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        row = self.db._execute(sql, comp.params).rows[0]
        return {name: _agg_value(a, v, comp) for (name, a), v in zip(aggs.items(), row)}

    # -- writes -------------------------------------------------------------------------
    def create(self, **kw):
        if self._related:
            f, parent = self._related
            kw.setdefault(f.name, parent)
        return self.model(**kw).save(self._dbobj)

    def bulk_create(self, objs, batch=500):
        """insert many objects in one transaction; their primary keys are filled in"""
        objs = list(objs)
        db = self.db
        for o in objs:
            o._fill_auto()
            o.full_clean()
        with db.transaction():
            _insert(db, self.model._meta, objs)
        return objs

    def get_or_create(self, defaults=None, **kw):
        try:
            return self.get(**kw), False
        except self.model.DoesNotExist:
            try:
                with self.db.transaction():
                    return self.create(**dict(kw, **(defaults or {}))), True
            except IntegrityError:  # someone else created it in between
                return self.get(**kw), False

    def upsert(self, on, update=None, **kw):
        """one statement: insert a row, or update the row whose `on` fields match (they need a unique constraint).
        Author.upsert(on="email", email=e, name=n) -> the row as it is now. update= names the fields a match
        changes (default: those given, except `on`; () changes none). Fields not given take their defaults on insert."""
        model, db = self.model, self.db
        meta, dia = model._meta, db.dialect
        names = (on,) if isinstance(on, str) else tuple(on)
        if not names:
            raise ValueError("upsert: on= names at least one field")
        bad = [n for n in tuple(names) + tuple(update or ()) if n not in meta.by_name]
        if bad:
            raise ValueError("upsert: %s has no field(s) %s" % (model.__name__, ", ".join(bad)))
        obj = model(**kw)
        obj._fill_auto()
        obj.full_clean()
        on = [meta.by_name[n] for n in names]
        if update is None:
            given = {meta.by_name[k] for k in kw}
            upd = [f for f in meta.fields if not f.primary_key and f not in on
                   and (f in given or (isinstance(f, DateTime) and f.auto_now))]
        else:
            upd = [meta.by_name[n] for n in update]
        d = obj.__dict__
        fields = [f for f in meta.fields if not (isinstance(f, AutoField) and d.get(f.attr) is None)]
        q = dia.quote
        db._execute(dia.upsert(q(meta.table), [q(f.column) for f in fields], [dia.param(i + 1) for i in range(len(fields))],
                               [q(f.column) for f in on], [q(f.column) for f in upd]),
                    [dia.to_db(f, d.get(f.attr)) for f in fields])
        # read it back: only this is the same on every database (RETURNING, OUTPUT and lastrowid all differ)
        return QuerySet(model, self._dbobj).get(**{f.attr: d[f.attr] for f in on})

    def _pk_subquery(self, comp):
        """SELECT pk FROM (SELECT t0.pk ... WHERE ...) sub -- the double wrap keeps MySQL happy"""
        meta = self.model._meta
        dia = self.db.dialect
        inner = QuerySet._select_sql(self._clone(_values=None, _select_related=(), _order=()), comp,
                                     [comp.col(comp.base, meta.pk)])
        return "SELECT %s FROM (%s) sub" % (dia.quote(meta.pk.column), inner)

    def _update_values(self, values):
        db = self.db
        dia = db.dialect
        meta = self.model._meta
        sets_comp = _Compiler(self.model, db, alias=None)
        sets = []
        for f, v in values.items():
            sets.append("%s = %s" % (dia.quote(f.column), sets_comp.value(v, f)))
        if not sets:
            return 0
        comp = _Compiler(self.model, db)
        comp.params = sets_comp.params  # placeholders continue numbering after the SET values
        sub = self._pk_subquery(comp)
        sql = "UPDATE %s SET %s WHERE %s IN (%s)" % (dia.quote(meta.table), ", ".join(sets),
                                                     dia.quote(meta.pk.column), sub)
        return db._execute(sql, comp.params).rowcount

    def update(self, **kw):
        """bulk UPDATE; returns the number of rows changed. Values may use F() expressions."""
        meta = self.model._meta
        values = {}
        for k, v in kw.items():
            f = meta.by_name.get(k)
            if f is None or f.primary_key:
                raise ValueError("cannot update %r on %s" % (k, self.model.__name__))
            if not isinstance(v, Expr):
                if isinstance(v, Model) and isinstance(f, ForeignKey):
                    v = v.pk
                if v is None:
                    if not f.null:
                        raise ValidationError({f.name: "is required"})
                else:
                    try:
                        v = f.clean(v)
                    except ValueError as e:
                        raise ValidationError({f.name: str(e)}) from None
            values[f] = v
        for f in meta.fields:
            if isinstance(f, DateTime) and f.auto_now and f not in values:
                now = _dt.datetime.now(_UTC)
                values[f] = now if f.tz else now.replace(tzinfo=None)
        return self._update_values(values)

    def delete(self):
        """bulk DELETE; returns the number of rows deleted (database FKs handle cascades)"""
        db = self.db
        dia = db.dialect
        meta = self.model._meta
        comp = _Compiler(self.model, db)
        sql = "DELETE FROM %s WHERE %s IN (%s)" % (dia.quote(meta.table), dia.quote(meta.pk.column),
                                                   self._pk_subquery(comp))
        return db._execute(sql, comp.params).rowcount


class M2MQuerySet(QuerySet):
    """book.tags / tag.books: a normal QuerySet plus link management"""

    def _ids(self, objs):
        out = []
        for o in objs:
            if isinstance(o, Model):
                if o.pk is None:
                    raise ValueError("save %r before linking it" % o)
                out.append(o.pk)
            else:
                out.append(o)
        return out

    def _ends(self):
        m, forward, obj = self._link
        th = m.through
        near, far = (m.src, m.dst) if forward else (m.dst, m.src)
        return th, near, far, obj

    def add(self, *objs):
        th, near, far, obj = self._ends()
        ids = list(dict.fromkeys(self._ids(objs)))
        if not ids:
            return
        with self.db.transaction():
            have = set(QuerySet(th, self._dbobj).filter(**{near.attr: obj.pk, far.attr + "__in": ids})
                       .values_list(far.attr, flat=True))
            new = [th(**{near.attr: obj.pk, far.attr: i}) for i in ids if i not in have]
            if new:
                _insert(self.db, th._meta, new)
        obj.__dict__.get("_prefetch", {}).clear()

    def remove(self, *objs):
        th, near, far, obj = self._ends()
        ids = self._ids(objs)
        if ids:
            QuerySet(th, self._dbobj).filter(**{near.attr: obj.pk, far.attr + "__in": ids}).delete()
        obj.__dict__.get("_prefetch", {}).clear()

    def clear(self):
        th, near, far, obj = self._ends()
        QuerySet(th, self._dbobj).filter(**{near.attr: obj.pk}).delete()
        obj.__dict__.get("_prefetch", {}).clear()

    def set(self, objs):
        th, near, far, obj = self._ends()
        want = list(dict.fromkeys(self._ids(objs)))
        with self.db.transaction():
            have = set(QuerySet(th, self._dbobj).filter(**{near.attr: obj.pk}).values_list(far.attr, flat=True))
            gone = [i for i in have if i not in set(want)]
            if gone:
                QuerySet(th, self._dbobj).filter(**{near.attr: obj.pk, far.attr + "__in": gone}).delete()
            new = [th(**{near.attr: obj.pk, far.attr: i}) for i in want if i not in have]
            if new:
                _insert(self.db, th._meta, new)
        obj.__dict__.get("_prefetch", {}).clear()

    def create(self, **kw):
        with self.db.transaction():
            o = self.model(**kw).save(self._dbobj)
            self.add(o)
        return o


# =====================================================================================================
# query builder: db.select / db.insert / db.update / db.delete
# =====================================================================================================
# Names are checked and quoted, never pasted in: "col", "t.col", "t.*", "*", and with an alias "books b",
# "b.title AS t". SQL beyond that (functions, subqueries) goes in as a sql("...") fragment, or through db.sql().
_REF = re.compile(r"\s*(\*|[A-Za-z_]\w*(?:\.(?:\*|[A-Za-z_]\w*))?)(?:\s+(?:[Aa][Ss]\s+)?([A-Za-z_]\w*))?\s*")


def _ref(dia, s, aliased=False):
    m = _REF.fullmatch(s) if isinstance(s, str) else None
    if m is None or (m.group(2) and (not aliased or m.group(1).endswith("*"))):
        raise ValueError("%r is not a %sname (other SQL goes through sql(...))" % (s, "table or column " if aliased
                                                                                    else "column "))
    sql = ".".join(p if p == "*" else dia.quote(p) for p in m.group(1).split("."))
    return sql + (" " + dia.quote(m.group(2)) if m.group(2) else "")  # no AS: Oracle refuses it for tables


def _name(dia, s):
    if not isinstance(s, str) or not re.fullmatch(r"[A-Za-z_]\w*", s):
        raise ValueError("%r is not a column name" % (s,))
    return dia.quote(s)


class _SQLCompiler(_Compiler):
    """the model compiler's where/having/order, over table and column names: "b.price__lt" -> "b"."price" <"""

    def __init__(self, db):
        super().__init__(None, db, alias=None)

    def resolve(self, path, allow_lookup=True):
        parts = path.split("__")
        lookup = "exact"
        if allow_lookup and len(parts) > 1 and parts[-1] in _LOOKUPS:
            lookup = parts.pop()
        return _ref(self.dia, "__".join(parts)), None, lookup


class _Statement:
    """a statement under construction. Every method returns a new one, so a half-built query can be reused."""
    _q = _NOQ

    def __init__(self, db, table):
        self.db, self._table = db, table

    def _with(self, **kw):
        s = copy.copy(self)
        s.__dict__.update(kw)
        return s

    def where(self, *qs, **kw):
        """where(price__lt=10), where(Q(a=1) | Q(b=2)), where({"b.price__lt": 10}) for qualified names"""
        return self._with(_q=Q(self._q, *(Q(**q) if isinstance(q, dict) else q for q in qs), **kw))

    def _where(self, comp, sql):
        w = comp.where(self._q)
        return sql + " WHERE " + w if w else sql

    def execute(self):
        """run it -> the number of rows changed, as the driver counts them"""
        return self.db._execute(*self.sql()).rowcount


class Select(_Statement):
    _joins = _group = _order = ()
    _having = _NOQ
    _limit = None
    _offset = 0
    _distinct = False

    def __init__(self, db, table, columns, aggregates):
        super().__init__(db, table)
        self._cols, self._aggs = tuple(columns), dict(aggregates)
        for a in self._aggs.values():
            if not isinstance(a, Agg):
                raise TypeError("select() keyword values must be Count/Sum/Avg/Min/Max")

    def from_(self, table):
        return self._with(_table=table)

    def join(self, table, left, right):
        """join("authors a", "a.id", "b.author_id"): JOIN authors a ON a.id = b.author_id"""
        return self._with(_joins=self._joins + (("JOIN", table, left, right),))

    def left_join(self, table, left, right):
        return self._with(_joins=self._joins + (("LEFT JOIN", table, left, right),))

    def group_by(self, *columns):
        return self._with(_group=self._group + columns)

    def having(self, *qs, **kw):
        """conditions on the aggregates, by their names: having(n__gt=1)"""
        return self._with(_having=Q(self._having, *qs, **kw))

    def order_by(self, *keys):
        """columns or aggregate names, "-" first for descending"""
        return self._with(_order=keys)

    def limit(self, n):
        return self._with(_limit=int(n))

    def offset(self, n):
        return self._with(_offset=int(n))

    def distinct(self):
        return self._with(_distinct=True)

    def sql(self):
        """-> (SQL, params) it would run"""
        if self._table is None:
            raise ValueError("select: say where from, with .from_(table)")
        comp = _SQLCompiler(self.db)
        dia = comp.dia
        cols = [c._render(dia, comp.p) if isinstance(c, SQL) else _ref(dia, c, True) for c in self._cols] \
            or ([] if self._aggs else ["*"])
        for name, a in self._aggs.items():
            comp.annotations[name] = comp.agg(a)
            cols.append("%s %s" % (comp.annotations[name], _name(dia, name)))
        sql = "SELECT %s%s FROM %s" % ("DISTINCT " if self._distinct else "", ", ".join(cols),
                                       _ref(dia, self._table, True))
        for kind, t, left, right in self._joins:
            sql += " %s %s ON %s = %s" % (kind, _ref(dia, t, True), _ref(dia, left), _ref(dia, right))
        sql = self._where(comp, sql)
        if self._group:
            sql += " GROUP BY " + ", ".join(_ref(dia, g) for g in self._group)
        having = comp.where(self._having)
        if having:
            sql += " HAVING " + having
        order = comp.order(self._order)
        if order:
            sql += " ORDER BY " + ", ".join(order)
        return dia.limit(sql, self._limit, self._offset, bool(order)), comp.params

    def all(self):
        """-> every row, as a dict"""
        return _dicts(self.db._execute(*self.sql()))

    def __iter__(self):
        return iter(self.all())

    def first(self):
        """-> the first row as a dict, or None"""
        rows = self.limit(1).all()
        return rows[0] if rows else None

    def value(self):
        """-> the first column of the first row, or None"""
        rows = self.db._execute(*self.limit(1).sql()).rows
        return rows[0][0] if rows else None

    def count(self):
        """-> how many rows the select returns"""
        q = self if self._limit is not None or self._offset else self._with(_order=())
        sql, params = q.sql()
        return int(self.db._execute("SELECT COUNT(*) FROM (%s) sub" % sql, params).rows[0][0])

    def execute(self):
        raise TypeError("a select is run with .all(), .first(), .value() or .count()")


class Insert(_Statement):
    _rows = ()
    _conflict = None
    _update = None

    def values(self, *rows, **kw):
        """values({"a": 1}, {"a": 2}) or values(a=1): one row per dict"""
        return self._with(_rows=self._rows + rows + ((kw,) if kw else ()))

    def on_conflict(self, *columns, update=None):
        """upsert: when a row duplicates these columns (a unique constraint), set update= columns on the row
        there instead (default: every column given but these; () changes nothing)"""
        if not columns:
            raise ValueError("on_conflict: name the unique column(s)")
        return self._with(_conflict=columns, _update=update)

    def statements(self):
        """-> [(SQL, params)], one per row"""
        if not self._rows:
            raise ValueError("insert: no values")
        dia = self.db.dialect
        table = _ref(dia, self._table)
        out = []
        for row in self._rows:
            if not row:
                raise ValueError("insert: an empty row")
            cols = [_name(dia, c) for c in row]
            ph = [dia.param(i + 1) for i in range(len(cols))]
            params = [v.pk if isinstance(v, Model) else v for v in row.values()]
            if self._conflict is None:
                sql = "INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(cols), ", ".join(ph))
            else:
                upd = [c for c in row if c not in self._conflict] if self._update is None else self._update
                sql = dia.upsert(table, cols, ph, [_name(dia, c) for c in self._conflict], [_name(dia, c) for c in upd])
            out.append((sql, params))
        return out

    def sql(self):
        s = self.statements()
        if len(s) > 1:
            raise ValueError("insert: %d rows are %d statements: use .statements()" % (len(s), len(s)))
        return s[0]

    def execute(self):
        """insert every row, in one transaction -> the number of rows written"""
        stmts = self.statements()
        if len(stmts) == 1:
            return self.db._execute(*stmts[0]).rowcount
        with self.db.transaction():
            return sum(self.db._execute(*s).rowcount for s in stmts)


class Update(_Statement):
    _set = {}

    def set(self, *values, **kw):
        """set(price=F("price") * 2, title="x") or set({"title": "x"})"""
        merged = dict(self._set)
        for v in values:
            merged.update(v)
        merged.update(kw)
        return self._with(_set=merged)

    def sql(self):
        if not self._set:
            raise ValueError("update: nothing to set")
        comp = _SQLCompiler(self.db)
        dia = comp.dia
        sets = ", ".join("%s = %s" % (_name(dia, k), comp.value(v, None)) for k, v in self._set.items())
        return self._where(comp, "UPDATE %s SET %s" % (_ref(dia, self._table), sets)), comp.params


class Delete(_Statement):
    def sql(self):
        comp = _SQLCompiler(self.db)
        return self._where(comp, "DELETE FROM %s" % _ref(comp.dia, self._table)), comp.params


# =====================================================================================================
# schema
# =====================================================================================================
def _literal(v):
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float, _decimal.Decimal)):
        return str(v)
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    raise ValueError("unsupported default literal %r" % (v,))


def _column_def(dia, f, for_add=False):
    if isinstance(f, AutoField):
        return "%s %s" % (dia.quote(f.column), dia.autoinc_pk(f.big))
    typ = dia.column_type(f)
    if dia.name == "postgresql" and f.kind == "bool":
        typ = "BOOLEAN"
    sql = "%s %s" % (dia.quote(f.column), typ)
    if f.primary_key:
        sql += " PRIMARY KEY"
    elif f.unique:
        sql += " UNIQUE"
    if for_add and f.has_default() and not callable(f.default) and f.default is not None:
        d = f.default
        if dia.name == "postgresql" and f.kind == "bool":
            sql += " DEFAULT " + ("TRUE" if d else "FALSE")
        else:
            sql += " DEFAULT " + _literal(d)
    if not f.null and not f.primary_key:
        sql += " NOT NULL"
    if isinstance(f, ForeignKey):
        t = f.target._meta
        sql += " REFERENCES %s (%s)" % (dia.quote(t.table), dia.quote(t.pk.column))
        if f.on_delete != "NO ACTION" and not (dia.name == "oracle" and f.on_delete == "RESTRICT"):
            sql += " ON DELETE " + f.on_delete
    return sql


def create_table_sql(model, dia, table=None):
    meta = model._meta
    parts = [_column_def(dia, f) for f in meta.fields]
    for group in meta.unique_together:
        parts.append("UNIQUE (%s)" % ", ".join(dia.quote(meta.by_name[n].column) for n in group))
    stmts = ["CREATE TABLE %s (%s)" % (dia.quote(table or meta.table), ", ".join(parts))]
    if table is None:  # (a table rebuild adds its indexes after the rename)
        for f in meta.fields:
            if (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key:
                stmts.append(_index_sql(dia, meta, f))
    return stmts


def _with_links(models):
    """models plus the link tables of their many-to-many fields"""
    out = list(models)
    for m in models:
        for mm in m._meta.m2m.values():
            if mm.through not in out:
                out.append(mm.through)
    return out


def _index_sql(dia, meta, f):
    name = ("ix_%s_%s" % (meta.table, f.column))[:30]  # Oracle < 12.2 limits identifiers to 30 chars
    return "CREATE INDEX %s ON %s (%s)" % (dia.quote(name), dia.quote(meta.table), dia.quote(f.column))


def _ordered(models):
    """foreign key targets before the tables that reference them"""
    out, seen = [], set()

    def visit(m, stack=()):
        if m in seen:
            return
        if m in stack:
            raise ValueError("foreign key cycle through %s" % m.__name__)
        for f in m._meta.fields:
            if isinstance(f, ForeignKey) and f.target is not m and f.target in models:
                visit(f.target, stack + (m,))
        seen.add(m)
        out.append(m)
    for m in models:
        visit(m)
    return out


def migrate(models, db=None, dry_run=False):
    """create missing tables, add missing columns and their indexes. Never drops or alters existing columns.
    Returns the SQL statements (run unless dry_run)."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    dia = db.dialect
    plan = []
    for m in _ordered(_with_links(models)):
        meta = m._meta
        existing = {r[0].lower() for r in db._execute(dia.columns_sql(), [meta.table]).rows}
        if not existing:
            plan += create_table_sql(m, dia)
            continue
        for f in meta.fields:
            if f.column.lower() in existing:
                continue
            if not f.null and not (f.has_default() and not callable(f.default) and f.default is not None):
                raise ValueError("%s.%s: a new NOT NULL column on an existing table needs a constant default "
                                 "(or null=True)" % (m.__name__, f.name))
            add = "ADD" if dia.name in ("mssql", "oracle") else "ADD COLUMN"
            plan.append("ALTER TABLE %s %s %s" % (dia.quote(meta.table), add, _column_def(dia, f, for_add=True)))
            if (f.index or isinstance(f, ForeignKey)) and not f.unique:
                plan.append(_index_sql(dia, meta, f))
    if not dry_run:
        with db.transaction() if dia.name in ("postgresql", "sqlite", "mssql") else contextlib.nullcontext():
            for stmt in plan:  # Postgres, SQLite and SQL Server run DDL inside the transaction: all or nothing
                db._execute(stmt)
    return plan


def drop_tables(models, db=None):
    """DROP the given tables (dependents first). Destroys data: meant for tests."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    for m in reversed(_ordered(_with_links(models))):
        cols = db._execute(db.dialect.columns_sql(), [m._meta.table]).rows
        if cols:
            db._execute("DROP TABLE %s" % db.dialect.quote(m._meta.table))


def diff(models, db=None):
    """compare models with the database -> {"missing_tables": [...], "missing_columns": {table: [...]},
    "extra_columns": {table: [...]}}. Extra columns are only reported: nothing is dropped automatically."""
    models = list(models)
    db = _db(db, models[0] if models else None)  # (else the database the models are bound to)
    out = {"missing_tables": [], "missing_columns": {}, "extra_columns": {}}
    for m in _ordered(_with_links(models)):
        meta = m._meta
        have = {r[0].lower(): r[0] for r in db._execute(db.dialect.columns_sql(), [meta.table]).rows}
        if not have:
            out["missing_tables"].append(meta.table)
            continue
        want = {c.lower() for c in meta.columns}
        missing = [c for c in meta.columns if c.lower() not in have]
        extra = sorted(have[c] for c in have if c not in want)
        if missing:
            out["missing_columns"][meta.table] = missing
        if extra:
            out["extra_columns"][meta.table] = extra
    return out


# =====================================================================================================
# explicit migrations: named, applied once, recorded in the orm_migrations table
# =====================================================================================================
def _table(x):
    return x._meta.table if isinstance(x, type) and issubclass(x, Model) else x


class Operation:
    def sql(self, db):
        """-> list of SQL statements for this database"""
        raise NotImplementedError

    def run(self, db):
        for stmt in self.sql(db):
            db._execute(stmt)

    def state(self, state):
        """apply this operation to a schema state {table: {"cols", "unique"}} (see make_migration)"""

    def __repr__(self):
        return "%s(%s)" % (type(self).__name__, ", ".join("%s=%r" % kv for kv in vars(self).items()))


class RenameColumn(Operation):
    def __init__(self, model_or_table, old, new):
        self.table, self.old, self.new = _table(model_or_table), old, new

    def sql(self, db):
        d = db.dialect
        if d.name == "mssql":
            return ["EXEC sp_rename N'%s.%s', N'%s', N'COLUMN'" % (self.table.replace("'", "''"),
                                                                  self.old.replace("'", "''"), self.new.replace("'", "''"))]
        return ["ALTER TABLE %s RENAME COLUMN %s TO %s" % (d.quote(self.table), d.quote(self.old), d.quote(self.new))]

    def state(self, state):
        t = _entry(state, self.table)
        t["cols"] = {self.new if c == self.old else c: f for c, f in t["cols"].items()}
        t["unique"] = tuple(tuple(self.new if c == self.old else c for c in g) for g in t["unique"])


class DropColumn(Operation):
    """destroys the column's data"""

    def __init__(self, model_or_table, column):
        self.table, self.column = _table(model_or_table), column

    def sql(self, db):
        d = db.dialect
        out = []
        ix = d.quote(("ix_%s_%s" % (self.table, self.column))[:30])
        if d.name == "sqlite":  # SQLite refuses to drop an indexed column
            out.append("DROP INDEX IF EXISTS %s" % ix)
        elif d.name == "mssql":
            out.append("DROP INDEX IF EXISTS %s ON %s" % (ix, d.quote(self.table)))
        out.append("ALTER TABLE %s DROP COLUMN %s" % (d.quote(self.table), d.quote(self.column)))
        return out

    def state(self, state):
        t = _entry(state, self.table)
        t["cols"].pop(self.column, None)
        t["unique"] = tuple(g for g in t["unique"] if self.column not in g)


class AlterColumn(Operation):
    """change a column's type and nullability to match the model's current field definition.
    On SQLite (which cannot alter columns) the table is rebuilt with its data, keeping foreign keys intact."""

    def __init__(self, model, field):
        self.model, self.field = model, field

    def sql(self, db):
        d = db.dialect
        f = self.model._meta.by_name[self.field]
        t, c = d.quote(self.model._meta.table), d.quote(f.column)
        typ = d.column_type(f)
        if d.name == "sqlite":
            return RebuildTable(self.model).sql(db)
        if d.name == "postgresql":
            return ["ALTER TABLE %s ALTER COLUMN %s TYPE %s USING %s::%s, ALTER COLUMN %s %s NOT NULL" % (
                t, c, typ, c, typ, c, "DROP" if f.null else "SET")]
        if d.name == "mysql":
            return ["ALTER TABLE %s MODIFY COLUMN %s %s %sNULL" % (t, c, typ, "" if f.null else "NOT ")]
        if d.name == "mssql":
            return ["ALTER TABLE %s ALTER COLUMN %s %s %sNULL" % (t, c, typ, "" if f.null else "NOT ")]
        return ["ALTER TABLE %s MODIFY (%s %s %sNULL)" % (t, c, typ, "" if f.null else "NOT ")]  # oracle

    def state(self, state):
        f = self.model._meta.by_name[self.field]
        _entry(state, self.model._meta.table)["cols"][f.column] = f


class RenameTable(Operation):
    def __init__(self, old, new):
        self.old, self.new = _table(old), _table(new)

    def sql(self, db):
        d = db.dialect
        if d.name == "mysql":
            return ["RENAME TABLE %s TO %s" % (d.quote(self.old), d.quote(self.new))]
        if d.name == "mssql":
            return ["EXEC sp_rename N'%s', N'%s'" % (self.old.replace("'", "''"), self.new.replace("'", "''"))]
        return ["ALTER TABLE %s RENAME TO %s" % (d.quote(self.old), d.quote(self.new))]

    def state(self, state):
        state[self.new] = state.pop(self.old, None) or _entry(state, self.new)


class DropTable(Operation):
    """destroys the table and its data"""

    def __init__(self, model_or_table):
        self.table = _table(model_or_table)

    def sql(self, db):
        return ["DROP TABLE %s" % db.dialect.quote(self.table)]

    def state(self, state):
        state.pop(self.table, None)


class AddIndex(Operation):
    def __init__(self, model, *fields, unique=False, name=None):
        self.model, self.fields, self.unique, self.name = model, fields, unique, name

    def sql(self, db):
        d = db.dialect
        meta = self.model._meta
        cols = [meta.by_name[f].column for f in self.fields]
        name = self.name or ("%s_%s_%s" % ("ux" if self.unique else "ix", meta.table, "_".join(cols)))[:30]
        return ["CREATE %sINDEX %s ON %s (%s)" % ("UNIQUE " if self.unique else "", d.quote(name), d.quote(meta.table),
                                                 ", ".join(d.quote(c) for c in cols))]

    def state(self, state):
        if len(self.fields) == 1 and not self.unique:
            _set_index(state, self.model._meta.table, self.model._meta.by_name[self.fields[0]].column, True)


class DropIndex(Operation):
    """drop an index that AddIndex or index=True made: DropIndex(Book, "title") takes column names"""

    def __init__(self, model_or_table, *columns, unique=False, name=None):
        self.table, self.columns, self.unique, self.name = _table(model_or_table), columns, unique, name

    def sql(self, db):
        d = db.dialect
        name = self.name or ("%s_%s_%s" % ("ux" if self.unique else "ix", self.table, "_".join(self.columns)))[:30]
        on = " ON %s" % d.quote(self.table) if d.name in ("mysql", "mssql") else ""
        return ["DROP INDEX %s%s" % (d.quote(name), on)]

    def state(self, state):
        if len(self.columns) == 1 and not self.unique:
            _set_index(state, self.table, self.columns[0], False)


class CreateTables(Operation):
    """create missing tables / add missing columns for these models (same as migrate())"""

    def __init__(self, *models):
        self.models = models

    def sql(self, db):
        return migrate(self.models, db, dry_run=True)

    def state(self, state):
        for m in _ordered(_with_links(self.models)):
            new = _snapshot(m)
            for c, f in new["cols"].items():
                state.setdefault(m._meta.table, new)["cols"].setdefault(c, f)


class RunSQL(Operation):
    """RunSQL("UPDATE tickets SET status_id = :new WHERE status_id = :old", new="closed", old="legacy"), run
    as db.sql(...).run(). Pass a dict for SQL that differs per database: RunSQL({"postgresql": "...", "*": "..."})"""

    def __init__(self, sql, **params):
        self.statements, self.params = sql, params

    def run(self, db):
        for stmt in self.sql(db):
            db.sql(stmt, **self.params).run()

    def sql(self, db):
        s = self.statements
        if isinstance(s, dict):
            s = s.get(db.dialect.name, s.get("*"))
            if s is None:
                raise ValueError("RunSQL has no statement for %s" % db.dialect.name)
        return [s] if isinstance(s, str) else list(s)


class RunPython(Operation):
    """RunPython(fn) calls fn(db) inside the migration, for changes to data written with the ORM. Query through
    the database you are given, Status.using(db), and use the models as they are when the migration
    runs: a model that later loses a column the code reads breaks the old migration."""

    def __init__(self, fn):
        self.fn = fn

    def sql(self, db):
        return ["-- python: %s" % getattr(self.fn, "__name__", self.fn)]

    def run(self, db):
        self.fn(db)


class RebuildTable(Operation):
    """recreate a table from the model definition and copy the data across (the SQLite way to alter columns).
    Columns present in both are copied; new columns get their defaults."""

    def __init__(self, model, renames=None):
        self.model, self.renames = model, renames or {}  # {new column: old column}

    def sql(self, db):
        d = db.dialect
        meta = self.model._meta
        have = {r[0] for r in db._execute(d.columns_sql(), [meta.table]).rows}
        tmp = "_new_" + meta.table
        cols = []
        srcs = []
        for f in meta.fields:
            src = self.renames.get(f.column, f.column)
            if src in have:
                cols.append(d.quote(f.column))
                srcs.append(d.quote(src))
            elif not f.null and not (f.has_default() and not callable(f.default)):
                raise ValueError("%s.%s is new and NOT NULL without a constant default" % (meta.table, f.name))
        out = create_table_sql(self.model, d, table=tmp)
        for f in meta.fields:  # constant defaults for brand-new columns
            src = self.renames.get(f.column, f.column)
            if src not in have and f.has_default() and not callable(f.default) and f.default is not None:
                cols.append(d.quote(f.column))
                srcs.append(_literal(f.default))
        out.append("INSERT INTO %s (%s) SELECT %s FROM %s" % (d.quote(tmp), ", ".join(cols), ", ".join(srcs),
                                                             d.quote(meta.table)))
        out.append("DROP TABLE %s" % d.quote(meta.table))
        out.append("ALTER TABLE %s RENAME TO %s" % (d.quote(tmp), d.quote(meta.table)))
        for f in meta.fields:
            if (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key:
                out.append(_index_sql(d, meta, f))
        return out

    def state(self, state):
        state[self.model._meta.table] = _snapshot(self.model)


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
        return bool(db._execute(db.dialect.columns_sql(), [self.table]).rows)


class ColumnExists(Precondition):
    def __init__(self, model_or_table, column):
        self.table, self.column = _table(model_or_table), column

    def __call__(self, db):
        return self.column.lower() in {r[0].lower() for r in db._execute(db.dialect.columns_sql(), [self.table]).rows}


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


class _AppliedMigration(Model):
    __table__ = "orm_migrations"
    name = Text(max_length=200, primary_key=True)
    applied = DateTime(auto_now_add=True)
    ran = Bool(default=True)  # false: recorded by on_fail="mark_ran", its operations never ran


def _load(migrations):
    """a list of Migration, or the path of a folder of migration files, which run in order of file name.
    A file sets `up` (a list of operations) and `down` (the operations that undo them, or None)."""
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


def _applied(db):
    """-> {name: whether its operations ran}"""
    migrate([_AppliedMigration], db)
    return {n: bool(r) for n, r in QuerySet(_AppliedMigration, db).values_list("name", "ran")}


def _run(db, name, ops, up):
    """run one migration's operations, then record it (up) or forget it (down)"""
    d = db.dialect
    if d.name == "sqlite":  # table rebuilds must not fire ON DELETE CASCADE: FK enforcement off, checked at the end
        db.execute_raw("PRAGMA foreign_keys = OFF")
    try:
        with db.transaction() if d.name in ("postgresql", "sqlite", "mssql") else contextlib.nullcontext():
            for op in ops:  # one at a time: later operations see earlier changes
                op.run(db)
            if d.name == "sqlite":
                bad = db._execute("PRAGMA foreign_key_check").rows
                if bad:
                    raise IntegrityError("migration %s breaks foreign keys: %r" % (name, bad[:5]))
            if up:
                _AppliedMigration(name=name).save(db)
            else:
                QuerySet(_AppliedMigration, db).filter(name=name).delete()
    finally:
        if d.name == "sqlite":
            db.execute_raw("PRAGMA foreign_keys = ON")


MIGRATION_LOCK_WAIT = 600.0  # seconds upgrade()/downgrade() wait for another server's migration run to end


@contextlib.contextmanager
def _migration_lock(db):
    """one upgrade()/downgrade() at a time per database, across processes and servers: servers that all
    migrate on start take turns, and the later ones find nothing left to do. PostgreSQL, MySQL and SQL
    Server only; the lock is the session's, so a run that dies releases it."""
    d = db.dialect
    with db._pin():
        if d.try_lock is None:
            yield
            return
        end = time.monotonic() + MIGRATION_LOCK_WAIT
        while not db._execute(d.try_lock).rows[0][0]:  # polled: a blocking wait would hit query_timeout
            if time.monotonic() > end:
                raise DatabaseError("another migration run still holds the lock after %g s" % MIGRATION_LOCK_WAIT)
            time.sleep(0.5)
        try:
            yield
        finally:
            with contextlib.suppress(Exception):  # a lost connection has already released it
                db._execute(d.unlock)


def upgrade(migrations, db, dry_run=False, to=None):
    """apply each migration not yet recorded, in order -> names applied (or, with dry_run, {name: [sql]}).
    migrations is a list of Migration or the path of a folder of migration files; `to` stops after that one.
    Each migration runs in one transaction on PostgreSQL, SQLite and SQL Server (all-or-nothing). MySQL and
    Oracle commit DDL immediately, so a failure there can leave a migration half-applied.
    Preconditions are checked when a migration is about to run; dry_run does not check them."""
    db = _db(db)
    migs = _load(migrations)
    if to is not None:
        migs = migs[:migs.index(_find(migs, to)) + 1]
    if dry_run:
        done = _applied(db)
        return {m.name: [s for op in m.operations for s in op.sql(db)] for m in migs if m.name not in done}
    out = []
    with _migration_lock(db):
        done = _applied(db)  # read under the lock: another server may just have applied some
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
                _AppliedMigration(name=m.name, ran=False).save(db)
            out.append(m.name)
    return out


apply_migrations = upgrade  # the name it had before downgrade() existed (db is now required)


def downgrade(migrations, db, dry_run=False, to=None):
    """revert applied migrations, newest first, by running their `down` operations -> names reverted (or, with
    dry_run, {name: [sql]}). Without `to` only the last applied one is reverted; to=name goes back to that
    migration, which stays applied; to="base" reverts all. Nothing runs if one of them has no `down`."""
    db = _db(db)
    migs = _load(migrations)
    with contextlib.nullcontext() if dry_run else _migration_lock(db):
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


# =====================================================================================================
# migration files: written from the difference between the models and the schema the files already build
# =====================================================================================================
def table(name, columns, unique=()):
    """a table as a migration file freezes it: table("books", {"id": AutoField(), "title": Text()}), keyed by
    column. The result stands in for a model in every operation, so the file keeps its meaning after the
    model it was written from changes. unique lists the column groups of __unique_together__."""
    attrs = {"__table__": name, "__unique_together__": unique}
    for col, f in columns.items():
        if isinstance(f, ForeignKey):
            if not col.endswith("_id"):
                raise ValueError("foreign key column %r must end in _id" % col)
            f.related_name, col = "+", col[:-3]  # no reverse accessor on the target
        attrs[col] = f
    return type("table:" + name, (Model,), attrs)  # (":" keeps it apart from real models in the registry)


def _entry(state, table):
    return state.setdefault(table, {"cols": {}, "unique": ()})


def _set_index(state, table, column, on):
    cols = _entry(state, table)["cols"]
    if column in cols:
        cols[column] = copy.copy(cols[column])  # (the field may belong to a model: change a copy)
        cols[column].index = on


def _snapshot(model):
    meta = model._meta
    return {"cols": {f.column: f for f in meta.fields},
            "unique": tuple(tuple(meta.by_name[n].column for n in g) for g in meta.unique_together)}


def _state(models):
    """the schema that models describe, in the form the files are replayed into"""
    state = {}
    CreateTables(*models).state(state)
    return state


def _indexed(f):
    return (f.index or isinstance(f, ForeignKey)) and not f.unique and not f.primary_key


def _field_src(f, full=True):
    """a field as the source text a migration file rebuilds it from. full=False leaves out what AlterColumn
    does not apply (index, default): two fields with the same short text need no AlterColumn."""
    a = []
    if isinstance(f, ForeignKey):
        t = f.target._meta
        a.append("db.table(%r, {%r: %s})" % (t.table, t.pk.column, _field_src(t.pk, False)))
        if f.on_delete != "CASCADE":
            a.append("on_delete=%r" % f.on_delete)
    elif isinstance(f, AutoField):
        a += ["big=True"] * f.big
    elif isinstance(f, Decimal):
        a += [str(f.max_digits), str(f.places)]
    elif isinstance(f, Text) and f.max_length:
        a.append("max_length=%d" % f.max_length)
    elif isinstance(f, DateTime) and not f.tz:
        a.append("tz=False")
    a += [k + "=True" for k in ("null", "unique", "index")[:3 if full else 2] if getattr(f, k)]
    if f.primary_key and not isinstance(f, AutoField):
        a.append("primary_key=True")
    d = f.default
    if full and isinstance(d, (int, float, str, _decimal.Decimal)):  # the constant defaults ADD COLUMN can carry
        a.append("default=%r" % (float(d) if isinstance(d, _decimal.Decimal) else d))
    cls = next(c for c in type(f).__mro__ if c.__module__ == __name__)  # a custom field freezes as its base class here
    return "db.%s(%s)" % (cls.__name__, ", ".join(a))


def _table_src(name, t):
    cols = "".join("    %r: %s,\n" % (c, _field_src(f)) for c, f in t["cols"].items())
    return "db.table(%r, {\n%s}%s)" % (name, cols, ", unique=%r" % (list(t["unique"]),) if t["unique"] else "")


def _ops(a, b, defs, suffix="", strict=True):
    """the operations, as lines of source, that take schema state a to state b. Order: new tables and columns,
    dropped columns, indexes, type changes, dropped tables. The tables they
    use are added to defs as {variable: source}."""
    def var(name):
        v = "t_" + re.sub(r"\W", "_", name) + suffix
        defs[v] = _table_src(name, b[name])
        return v

    schema = []
    for name, t in b.items():  # (b lists foreign key targets first)
        was = a.get(name) or {"cols": {}}
        cols, had = t["cols"], was["cols"] or t["cols"]
        new = [c for c in cols if c not in had]
        for c in new if strict else ():
            if not cols[c].null and "default=" not in _field_src(cols[c]):
                raise ValueError("%s.%s: a new NOT NULL column on an existing table needs a constant default "
                                 "(or null=True)" % (name, c))
        if new or not was["cols"]:
            schema.append("db.CreateTables(%s)," % var(name))
        schema += ["db.DropColumn(%r, %r)," % (name, c) for c in had if c not in cols]
        both = [(c, f, had[c]) for c, f in cols.items() if c in had]
        for c, f, old in both:  # before the type changes: on SQLite those rebuild the table with b's indexes
            if _indexed(f) != _indexed(old):
                schema.append("db.AddIndex(%s, %r)," % (var(name), c) if _indexed(f) else
                              "db.DropIndex(%r, %r)," % (name, c))
        for c, f, old in both:
            if _field_src(f, False) != _field_src(old, False):
                note = "  # unique changed: only SQLite applies that here" if f.unique != old.unique else ""
                schema.append("db.AlterColumn(%s, %r),%s" % (var(name), c, note))
    return schema + ["db.DropTable(%r)," % n for n in reversed(list(a)) if n not in b]


def _write(path, name, defs, up, down, dry_run=False):
    body = "".join("%s = %s\n\n" % kv for kv in defs.items()) + "up = [\n%s]\n\n" % "".join("    %s\n" % x for x in up)
    body += "down = [\n%s]\n" % "".join("    %s\n" % x for x in down)
    text = '"""%s"""\nfrom hayabusa import db\n\n' % name.replace('"', "'") + body
    if dry_run:
        return text
    os.makedirs(path, exist_ok=True)
    n = max([int(x[:4]) for x in _stems(path) if x[:4].isdigit()], default=0) + 1
    file = os.path.join(path, "%04d_%s.py" % (n, re.sub(r"\W+", "_", name).strip("_").lower() or "auto"))
    with open(file, "x", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return file


def make_migration(models, name=None, path="migrations", dry_run=False, empty=False):
    """compare the models with the schema the migration files in `path` build, and write the next file: `up`
    closes the difference, `down` undoes it. Both are plain lists to edit (a rename shows up as a drop and
    an add: replace the pair with RenameColumn). Returns the new file's path (with dry_run its text, and
    nothing is written), or None when the models and the files agree. No database is needed.
    empty=True writes a file with empty lists, for changes you write yourself (RunSQL, RunPython)."""
    if empty:
        return _write(path, name or "data", {}, [], [], dry_run)
    migs, old, new, defs = _load(path), {}, _state(models), {}
    for m in migs:
        for op in m.operations:
            op.state(old)
    up = _ops(old, new, defs)
    if not up:
        return None
    return _write(path, name or ("auto" if migs else "initial"), defs, up, _ops(new, old, defs, "_old", False), dry_run)

