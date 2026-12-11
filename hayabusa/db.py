"""hayabusa.db: databases and models for hayabusa, on PostgreSQL, MySQL/MariaDB, SQLite, SQL Server and Oracle.

    from datetime import date, datetime
    from decimal import Decimal
    from hayabusa.db import Database, Model, col, ref, many, fn, sql, migrate
    db = Database("postgresql://user:pass@localhost/app")    # or sqlite:///app.db, mysql://..., mssql://..., oracle://...

    class Author(Model):
        name: str = col(max_length=100)
        email: str = col(max_length=200, unique=True)
        joined: datetime = col(auto_now_add=True)

    class Book(Model):
        title: str = col(max_length=200, index=True)
        price: Decimal = col(digits=10, places=2, default=0)
        published: date | None                                    # nullable
        author: Author = ref(backref="books", on_delete="cascade")
        tags: list[str] = []                                      # JSON

    db.bind(Author, Book)                                         # these models use db
    migrate([Author, Book])                                       # create/add only; never drops

    ann = Author.create(name="Ann", email="ann@example.com")
    Book.create(title="Go", price=12, author=ann)
    Author.upsert({"email": "ann@example.com", "name": "Ann B."}, conflict=[Author.email])   # insert, or update
    cheap = Book.where(Book.price < 20, Book.author.name.icontains("an")).order(-Book.price).limit(10)
    for b in cheap.include(Book.author):                          # nothing runs before the loop (or .all())
        print(b.title, b.author.name)
    Book.where(author=ann).update(price=Book.price * 2)           # name=value is an equality
    Book.where((Book.price > 10) | ~Book.title.startswith("G")).count()
    Book.where().select(Book.author.name, n=fn.count(), avg=fn.avg(Book.price)).all()   # grouped: [{"name": ...}]
    db.table("books b").join("authors a", on="a.id = b.author_id").where(sql("b.price < :p", p=20)) \
        .select("a.name", "b.title").all()                        # the same Query on tables by name -> dicts
    db.sql("SELECT title FROM books WHERE price < :max", max=20).all()   # native SQL -> [{"title": "Go"}]
    with db.transaction():
        ...

Drivers: SQLite uses the stdlib sqlite3. PostgreSQL needs psycopg 3, MySQL/MariaDB needs PyMySQL
(or mysqlclient), SQL Server needs pyodbc, Oracle needs python-oracledb. Identifiers only ever come from
model definitions or are checked and quoted; every value is sent as a bound parameter.
"""
import contextlib
import copy
import datetime as _dt
import decimal as _decimal
import json as _json
import logging
import os
import re
import inspect
import runpy
import sys
import threading
import time
import types
import typing
import uuid as _uuid
from urllib.parse import parse_qsl, unquote, urlsplit

__all__ = ["Database", "Model", "col", "ref", "many", "fn", "sql", "ident", "Query",
           "migrate", "drop_tables", "diff", "Migration", "apply_migrations", "RenameColumn", "DropColumn",
           "AlterColumn", "RenameTable", "DropTable", "AddIndex", "CreateTables", "RunSQL", "RebuildTable",
           "upgrade", "downgrade", "DropIndex", "RunPython", "table", "make_migration",
           "TableExists", "ColumnExists", "SQLCheck", "Not", "PreconditionFailed",
           "DbError", "NotFound", "MultipleFound", "Conflict", "Unavailable", "NotLoaded", "ValidationError"]


class DbError(Exception):
    """every error this module raises is one of these: catch DbError for all of them"""


class NotFound(DbError):
    """get() or one() matched no row. Each model has its own: except Book.NotFound"""


class MultipleFound(DbError):
    """get() or one() matched more than one row"""


class Conflict(DbError):
    """the database refused a write: a unique, foreign key, not-null or check constraint"""


class Unavailable(DbError):
    """the database cannot be reached: the connect failed, the connection was lost, or every connection
    stayed in use for pool_timeout seconds"""


class NotLoaded(DbError):
    """book.author was read, and the query that gave the book did not load it: add include(Book.author)"""


class PreconditionFailed(DbError):
    """a migration's precondition is false and its on_fail is halt"""


class ValidationError(DbError, ValueError):
    """values a model refuses, before anything is sent: .errors maps each field to its message"""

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
        self._sql = {}  # query shape -> its SQL, so a repeated query skips the compiler (Query._fetch)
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
        dialects = {"postgresql": PostgresDialect, "postgres": PostgresDialect, "sqlite": SQLiteDialect,
                    "mysql": MySQLDialect, "mariadb": MySQLDialect, "mssql": MSSQLDialect,
                    "sqlserver": MSSQLDialect, "oracle": OracleDialect}
        if self.scheme not in dialects:
            raise ValueError("unsupported database URL scheme %r: use %s" % (self.scheme, ", ".join(sorted(dialects))))
        self.dialect = dialects[self.scheme]()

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
            raise Unavailable("database unavailable (recent connect failure)")  # every request wait for it
        try:
            return self._open()
        except (ImportError, ValueError):  # the driver is not installed, or the URL names no database we know
            raise
        except Exception as e:
            self._down_until = time.monotonic() + FAIL_FAST_SECONDS
            raise Unavailable("cannot connect to the database: %s" % (str(e).strip() or type(e).__name__)) from e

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
                    raise Unavailable("no free database connection after %g s (max_connections=%d)"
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
                    raise Unavailable(str(e)) from None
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

    def bind(self, *models):
        """make these models (and their many-to-many link tables) use this database: db.bind(Author, Book).
        A model uses one database at a time: binding it again moves it. Bind at startup, before requests."""
        for m in models:
            if not (isinstance(m, type) and issubclass(m, Model)):
                raise TypeError("bind() takes model classes: db.bind(Author, Book), not %r" % (m,))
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

    def table(self, name):
        """a query on a table by name, for what no model covers: db.table("books b").where(...).all() gives
        dicts. The same Query as Book.where(...): where, order, limit, select, group, having, join; update,
        delete, insert and upsert write."""
        _ref(self.dialect, name, True)
        return Query(None, self, name)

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
        return Conflict(msg)
    return DbError(msg)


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


def _db(db, model=None):
    """the database to use: the one given, else the one the model is bound to"""
    db = db or (model._meta.db if model is not None else None)
    if db is None:
        if model is None:
            raise RuntimeError("no database given")
        raise RuntimeError("%s is not bound to a database: call db.bind(%s)" % (model.__name__, model.__name__))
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
        self.col = Col(model, (name,))

    def __get__(self, obj, owner):
        """Book.price is the column, for conditions; book.price is the value, kept on the instance"""
        if obj is None:
            return self.col
        raise AttributeError("%s.%s is not loaded" % (owner.__name__, self.attr))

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
            self.to = _named_model(self.to, self.model)
        return self.to

    def bind(self, model, name):
        super().bind(model, name)
        self.column = name + "_id"
        self.attr = name + "_id"
        setattr(model, name, _ForwardDescriptor(self))
        setattr(model, self.attr, self)  # Book.author_id: the same column as Book.author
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
        _free_name(tgt, rel)
        setattr(tgt, rel, _ReverseDescriptor(self, Col(tgt, (rel,))))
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
            self.to = _named_model(self.to, self.owner)
        return self.to

    def bind(self, owner, name):
        self.owner, self.name = owner, name
        owner._meta.m2m[name] = self
        setattr(owner, name, _M2MDescriptor(self, True, Col(owner, (name,))))
        if isinstance(self.to, str) and self.to not in Model._registry:
            Model._pending_m2m.append(self)
        else:
            self._bind_reverse()

    def _bind_reverse(self):
        rel = self.related_name or self.owner.__name__.lower() + "_set"
        self.reverse_name = rel
        _free_name(self.target, rel)
        setattr(self.target, rel, _M2MDescriptor(self, False, Col(self.target, (rel,))))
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
    def __init__(self, m, forward, col):
        self.m, self.forward, self.col = m, forward, col

    def __get__(self, obj, owner):
        if obj is None:
            return self.col
        m = self.m
        m.through  # build the link model so src/dst exist
        other = m.target if self.forward else m.owner
        q = M2MQuery(other, obj._db)
        q._where = (Cmp("=", Col(other, (m.reverse_name if self.forward else m.name,)), obj.pk),)
        q._link = (m, self.forward, obj)
        q._cache = obj.__dict__.get("_prefetch", {}).get(m.name if self.forward else m.reverse_name)
        return q

    def __set__(self, obj, value):
        raise AttributeError("use .set([...]) to replace many-to-many links")


class _ForwardDescriptor:
    """Book.author -> the column; book.author -> Author (loaded once, cached); book.author = a sets author_id"""

    def __init__(self, f):
        self.f = f

    def __get__(self, obj, owner):
        if obj is None:
            return self.f.col
        d = obj.__dict__
        cache = d.setdefault("_cache", {})
        name = self.f.name
        if name not in cache:
            fk = d.get(self.f.attr)
            if fk is None:
                return None
            if not d.get("_lazy"):  # no query hides behind an attribute: a loop over books would run one each
                raise NotLoaded("%s.%s is not loaded: add .include(%s.%s) to the query, or .lazy() to load on "
                                "access" % (owner.__name__, name, owner.__name__, name))
            cache[name] = Query(self.f.target, obj._db).lazy().get(fk)
        return cache[name]

    def __set__(self, obj, value):
        if value is not None and not isinstance(value, self.f.target):
            raise TypeError("%s must be a %s instance" % (self.f.name, self.f.target.__name__))
        if value is not None and value.pk is None:
            raise ValueError("save the %s before assigning it" % self.f.target.__name__)
        obj.__dict__[self.f.attr] = None if value is None else value.pk
        obj.__dict__.setdefault("_cache", {})[self.f.name] = value


class _ReverseDescriptor:
    """Author.books -> the relation, for conditions; author.books -> a Query of the books whose author this is
    (rows loaded by include() are reused)"""

    def __init__(self, f, col):
        self.f, self.col = f, col

    def __get__(self, obj, owner):
        if obj is None:
            return self.col
        q = Query(self.f.model, obj._db).where(self.f.col == obj.pk)
        q._related = (self.f, obj)
        q._cache = obj.__dict__.get("_prefetch", {}).get(self.f.related_name or self.f.model.__name__.lower() + "_set")
        return q


def _named_model(name, near):
    """the model a string names: the one in the module of the model that refers to it, else the last defined"""
    m = getattr(sys.modules.get(near.__module__), name, None)
    if not (isinstance(m, type) and issubclass(m, Model)):
        m = Model._registry.get(name)
    if m is None:
        raise TypeError("%s refers to a model %r that is not defined" % (near.__name__, name))
    return m


def _free_name(model, name):
    """a field or relation must not take the name of something the model class already has"""
    if name in _RESERVED or isinstance(model.__dict__.get(name), (Field, _ForwardDescriptor, _ReverseDescriptor,
                                                                   _M2MDescriptor)):
        raise TypeError("%s.%s: the name is taken%s" % (model.__name__, name, " by hayabusa.db: pick another"
                                                        if name in _RESERVED else ""))


class _Spec:
    """what col(), ref() and many() return: the options of a field whose type is in the annotation"""
    __slots__ = ("kind", "options")

    def __init__(self, kind, options):
        self.kind, self.options = kind, options


def col(**options):
    """options of a column whose type is its annotation: title: str = col(max_length=200, index=True).
    For every type: default (a value or a function), unique, index, primary_key, column (its name in the table).
    str: max_length. Decimal: digits, places. int: big. datetime: tz, auto_now, auto_now_add."""
    return _Spec("col", options)


def ref(backref=None, on_delete="cascade", **options):
    """options of a reference to another model: author: Author = ref(backref="books", on_delete="cascade").
    backref names the way back (author.books); on_delete is "cascade", "set null", "restrict" or "no action";
    also default, unique, index."""
    return _Spec("ref", dict(options, related_name=backref, on_delete=on_delete.upper()))


def many(backref=None, table=None):
    """options of a many-to-many relation: tags: list[Tag] = many(backref="books"). table names the link table."""
    return _Spec("many", {"related_name": backref, "table": table})


_TYPES = {str: Text, int: Int, float: Float, bool: Bool, _decimal.Decimal: Decimal, _dt.datetime: DateTime,
          _dt.date: Date, _dt.time: Time, dict: JSON, list: JSON, typing.Any: JSON, bytes: Bytes, _uuid.UUID: UUID}
_FWD = re.compile(r"""(?P<many>list\[)?["']?(?P<name>[A-Za-z_]\w*)["']?(?(many)\])(?P<null>\|None)?""")


def _annotation(a, cls):
    """a field's annotation -> (its type, or the name of a model not defined yet; nullable; many)"""
    null = many = False
    if isinstance(a, typing.ForwardRef):
        a = a.__forward_arg__
    if isinstance(a, str):
        try:
            a = eval(a, dict(vars(sys.modules[cls.__module__])), dict(vars(cls)))
        except NameError:
            m = _FWD.fullmatch(a.replace(" ", ""))
            if m is None:
                raise TypeError("%s: cannot read the annotation %r" % (cls.__name__, a)) from None
            return m.group("name"), bool(m.group("null")), bool(m.group("many"))
    if typing.get_origin(a) in (typing.Union, types.UnionType):
        args = [x for x in typing.get_args(a) if x is not type(None)]
        if len(args) != 1 or len(typing.get_args(a)) != 2:
            raise TypeError("%s: a column has one type, or one type | None, not %r" % (cls.__name__, a))
        null, a = True, args[0]
    if typing.get_origin(a) is list and len(typing.get_args(a)) == 1:
        inner = typing.get_args(a)[0]
        inner = inner.__forward_arg__ if isinstance(inner, typing.ForwardRef) else inner
        if isinstance(inner, str) or isinstance(inner, type) and issubclass(inner, Model):
            return inner, null, True
    return typing.get_origin(a) or a, null, many


def _field(cls, name, annotation, spec):
    """the field an annotated attribute declares"""
    base, null, is_many = _annotation(annotation, cls)
    if not isinstance(spec, _Spec):
        if isinstance(spec, (list, dict)):  # each row gets its own copy, as a function default would give
            spec = (lambda v: lambda: copy.deepcopy(v))(spec)
        spec = _Spec(None, {} if spec is _NOTSET else {"default": spec})
    o = dict(spec.options)
    model = isinstance(base, str) or isinstance(base, type) and issubclass(base, Model)
    want = "many" if is_many else "ref" if model else "col"
    if spec.kind not in (None, want):
        raise TypeError("%s.%s: %s() does not fit the type %r: use %s()" % (cls.__name__, name, spec.kind, annotation, want))
    try:
        if is_many:
            if null:
                raise TypeError("a list of models cannot be None")
            return ManyToMany(base, **o)
        if model:
            return ForeignKey(base, null=null, **o)
        ftype = _TYPES.get(base)
        if ftype is None:
            raise TypeError("no column type for %r" % (annotation,))
        if "digits" in o:
            o["max_digits"] = o.pop("digits")
        if ftype is Int and o.pop("big", False):
            ftype = BigInt
        return ftype(null=null, **o)
    except (TypeError, ValueError) as e:
        raise type(e)("%s.%s: %s" % (cls.__name__, name, e)) from None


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
        for k, a in inspect.get_annotations(cls).items():
            v = cls.__dict__.get(k, _NOTSET)
            if k[:1] != "_" and not isinstance(v, (Field, ManyToMany)) and typing.get_origin(a) is not typing.ClassVar:
                setattr(cls, k, _field(cls, k, a, v))
        for k, v in cls.__dict__.items():
            if isinstance(v, (Field, ManyToMany, _Spec)):
                if isinstance(v, _Spec):
                    raise TypeError("%s.%s: %s() needs a type: %s: <type> = %s(...)" % (cls.__name__, k, v.kind, k, v.kind))
                if k in _RESERVED:
                    raise TypeError("%s.%s: the name is taken by hayabusa.db: pick another" % (cls.__name__, k))
        declared = sorted(((k, v) for k, v in cls.__dict__.items() if isinstance(v, Field)), key=lambda kv: kv[1]._order)
        m2ms = [(k, v) for k, v in cls.__dict__.items() if isinstance(v, ManyToMany)]
        pk = next((f for _, f in declared if f.primary_key), None)
        if pk is None:
            pk = AutoField()
            pk.bind(cls, "id")
            cls.id = pk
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
        cls.NotFound = type("NotFound", (NotFound,), {"__qualname__": cls.__name__ + ".NotFound"})
        cls.MultipleFound = type("MultipleFound", (MultipleFound,), {"__qualname__": cls.__name__ + ".MultipleFound"})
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

    def __setattr__(self, name, value):
        f = self._meta.by_name.get(name)
        if f is not None:  # remembered, so that save() writes this column and no other
            d = self.__dict__
            d.setdefault("_dirty", set()).add(f.attr)
            if name == f.attr and "_cache" in d:
                d["_cache"].pop(f.name, None)  # book.author_id = 3: the author loaded before is not it
        object.__setattr__(self, name, value)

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

    def full_clean(self, fields=None):
        """check and normalize the values (all, or these fields); ValidationError names every bad one"""
        errors = {}
        d = self.__dict__
        for f in self._meta.fields if fields is None else fields:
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

    def save(self, db=None):
        """insert a new row, or update the columns changed since the row was loaded: two requests that edit
        different columns of one row both keep their change. (A JSON value may change in place, so it is always
        written.) -> self"""
        db = _db(db or self._db, type(self))
        meta = self._meta
        d = self.__dict__
        self._fill_auto()
        if self._saved and self.pk is not None:
            dirty = d.get("_dirty", ())
            fields = [f for f in meta.fields if not f.primary_key and (
                f.attr in dirty or f.kind == "json" and f.attr in d or isinstance(f, DateTime) and f.auto_now)]
            self.full_clean(fields)
            Query(meta.model, db).where(meta.pk.col == self.pk)._update_values({f: d[f.attr] for f in fields})
        else:
            self.full_clean()
            _insert(db, meta, [self])
        d.pop("_dirty", None)
        d["_db"] = db
        d["_saved"] = True
        return self

    def delete(self, db=None):
        if self.pk is None:
            raise ValueError("cannot delete an unsaved %s" % type(self).__name__)
        Query(self._meta.model, _db(db or self._db, type(self))).where(self._meta.pk.col == self.pk).delete()
        self.__dict__["_saved"] = False

    def refresh(self):
        fresh = Query(self._meta.model, self._db).get(self.pk)
        self.__dict__.update({k: v for k, v in fresh.__dict__.items() if not k.startswith("_")})
        self.__dict__.pop("_cache", None)
        self.__dict__.pop("_dirty", None)
        return self


class _ClassQuery:
    """Book.where(...), Book.get(...): a query method, called on the model class. An instance refuses it:
    book.where(...) would read as if it were about that one row."""
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __get__(self, obj, owner):
        if obj is not None:
            raise AttributeError("%s() is called on the class: %s.%s(...)" % (self.name, owner.__name__, self.name))
        return getattr(Query(owner), self.name)


# the whole query surface of a model class; everything else is on the Query that where() returns
for _n in ("where", "get", "all", "create", "insert", "upsert", "using"):
    setattr(Model, _n, _ClassQuery(_n))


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
        d.pop("_dirty", None)
        d["_db"] = db
        d["_saved"] = True


# =====================================================================================================
# expressions: columns, conditions, functions
# =====================================================================================================
class Node:
    """anything that becomes SQL inside a query: a column, a function call, a condition. Comparing gives a
    condition (Book.price < 20); & | ~ combine conditions; + - * / compute; -x and x.desc() order descending."""
    __slots__ = ()
    __hash__ = object.__hash__

    def _sql(self, c):
        raise NotImplementedError

    def _key(self, leaves):
        """a hashable key for this node's shape, its compared values appended to leaves; None when a value
        decides the SQL itself"""
        return None

    def __bool__(self):
        raise TypeError("a column or condition has no truth value: combine conditions with & | ~ (not and, or, "
                        "not), and test membership with .in_([...])")

    def __eq__(self, other):
        return Cmp("=", self, other)

    def __ne__(self, other):
        return Cmp("<>", self, other)

    def __lt__(self, other):
        return Cmp("<", self, other)

    def __le__(self, other):
        return Cmp("<=", self, other)

    def __gt__(self, other):
        return Cmp(">", self, other)

    def __ge__(self, other):
        return Cmp(">=", self, other)

    def __and__(self, other):
        return Logic("AND", self, other)

    def __or__(self, other):
        return Logic("OR", self, other)

    def __invert__(self):
        return Negate(self)

    def _bin(op):
        def f(self, other):
            return Bin(op, self, other)

        def r(self, other):
            return Bin(op, other, self)
        return f, r

    __add__, __radd__ = _bin("+")
    __sub__, __rsub__ = _bin("-")
    __mul__, __rmul__ = _bin("*")
    __truediv__, __rtruediv__ = _bin("/")
    del _bin

    def __neg__(self):
        return Order(self, True)

    def desc(self):
        return Order(self, True)

    def asc(self):
        return Order(self, False)

    def in_(self, values):
        """Book.id.in_([1, 2, 3]); an empty list matches nothing"""
        return In(self, list(values))

    def between(self, low, high):
        return Between(self, low, high)

    def is_null(self, null=True):
        return Cmp("=" if null else "<>", self, None)

    def contains(self, text):
        return Like(self, "%%%s%%", text, False)

    def startswith(self, text):
        return Like(self, "%s%%", text, False)

    def endswith(self, text):
        return Like(self, "%%%s", text, False)

    def icontains(self, text):
        return Like(self, "%%%s%%", text, True)

    def istartswith(self, text):
        return Like(self, "%s%%", text, True)

    def iendswith(self, text):
        return Like(self, "%%%s", text, True)

    def iexact(self, text):
        return Like(self, None, text, True)


_PLAIN = frozenset({int, float, str, bool, bytes, _decimal.Decimal, _dt.datetime, _dt.date, _dt.time, _uuid.UUID})


class Col(Node):
    """a column of a model, as an object: Book.price, and along relations Book.author.name, Author.books.title,
    Book.tags.name. A name the model does not have fails right here, with AttributeError."""
    __slots__ = ("_model", "_parts")

    def __init__(self, model, parts):
        self._model, self._parts = model, parts

    def __getattr__(self, name):
        if name[:1] == "_":
            raise AttributeError(name)
        tgt = _reach(self._model, self._parts)
        if tgt is None:
            raise AttributeError("%r is a column, not a relation: it has no %r" % (self, name))
        m = tgt._meta
        if not (name in m.by_name or name in m.reverse or name in m.m2m or name in m.m2m_reverse):
            raise AttributeError("%s has no field %r" % (tgt.__name__, name))
        return Col(self._model, self._parts + (name,))

    def __repr__(self):
        return ".".join((self._model.__name__,) + self._parts)

    def _sql(self, c):
        return c.resolve(self)[0]


# names a field or relation cannot take: they would hide a method of the model, or of its columns (Book.author.<name>)
_RESERVED = frozenset(n for n in dir(Model) + dir(Col) if n[:1] != "_")


def _reach(model, parts):
    """the model a relation path leads to, or None when the path ends at a plain column"""
    for name in parts:
        meta = model._meta
        f = meta.by_name.get(name)
        if isinstance(f, ForeignKey):
            model = f.target
        elif f is not None:
            return None
        elif name in meta.reverse:
            model = meta.reverse[name].model
        elif name in meta.m2m:
            model = meta.m2m[name].target
        else:
            model = meta.m2m_reverse[name].owner
    return model


def _col(model, name):
    """the column or relation of a model by its name, for where(name=value)"""
    m = model._meta
    f = m.by_name.get(name)
    if f is not None:
        return f.col
    if name in m.reverse or name in m.m2m or name in m.m2m_reverse:
        return Col(model, (name,))
    raise ValueError("%s has no field %r" % (model.__name__, name))


class Cmp(Node):
    __slots__ = ("op", "lhs", "rhs")

    def __init__(self, op, lhs, rhs):
        self.op, self.lhs, self.rhs = op, lhs, rhs

    def _sql(self, c):
        left, f = c.resolve(self.lhs) if type(self.lhs) is Col else (c.sql(self.lhs), None)
        if self.rhs is None:
            if self.op not in ("=", "<>"):
                raise ValueError("None compares with == and != only")
            return "%s IS %sNULL" % (left, "" if self.op == "=" else "NOT ")
        return "%s %s %s" % (left, self.op, c.value(self.rhs, f))

    def _key(self, leaves):
        if type(self.lhs) is Col and type(self.rhs) in _PLAIN:
            leaves.append(self)
            return self.op, self.lhs._parts
        return None


class Logic(Node):
    __slots__ = ("op", "items")

    def __init__(self, op, *items):
        for x in items:
            if not isinstance(x, Node):
                raise TypeError("%r is not a condition" % (x,))
        self.op, self.items = op, items

    def _sql(self, c):
        return "(%s)" % (" %s " % self.op).join(c.cond(x) for x in self.items)

    def _key(self, leaves):
        keys = [x._key(leaves) for x in self.items]
        return None if None in keys else (self.op, *keys)


class Negate(Node):
    __slots__ = ("item",)

    def __init__(self, item):
        self.item = item

    def _sql(self, c):
        return "NOT (%s)" % c.cond(self.item)

    def _key(self, leaves):
        k = self.item._key(leaves)
        return k and ("NOT", k)


class In(Node):
    __slots__ = ("lhs", "values")

    def __init__(self, lhs, values):
        self.lhs, self.values = lhs, values

    def _sql(self, c):
        left, f = c.resolve(self.lhs) if type(self.lhs) is Col else (c.sql(self.lhs), None)
        if not self.values:
            return c.dia.empty_false()
        return "%s IN (%s)" % (left, ", ".join(c.value(v, f) for v in self.values))


class Between(Node):
    __slots__ = ("lhs", "low", "high")

    def __init__(self, lhs, low, high):
        self.lhs, self.low, self.high = lhs, low, high

    def _sql(self, c):
        left, f = c.resolve(self.lhs) if type(self.lhs) is Col else (c.sql(self.lhs), None)
        return "%s BETWEEN %s AND %s" % (left, c.value(self.low, f), c.value(self.high, f))


def _like_escape(s):
    return s.replace("!", "!!").replace("%", "!%").replace("_", "!_")


class Like(Node):
    __slots__ = ("lhs", "pattern", "text", "insensitive")

    def __init__(self, lhs, pattern, text, insensitive):
        if not isinstance(text, str):
            raise TypeError("a text match needs a string, not %r" % (text,))
        self.lhs, self.pattern, self.text, self.insensitive = lhs, pattern, text, insensitive

    def _sql(self, c):
        left = c.sql(self.lhs)
        if self.pattern is None:
            return "LOWER(%s) = LOWER(%s)" % (left, c.p(self.text))
        return c.dia.like(left, c.p(self.pattern % _like_escape(self.text)), self.insensitive)


class Bin(Node):
    __slots__ = ("op", "lhs", "rhs")

    def __init__(self, op, lhs, rhs):
        self.op, self.lhs, self.rhs = op, lhs, rhs

    def _sql(self, c):
        return "(%s %s %s)" % (c.sql(self.lhs), self.op, c.sql(self.rhs))


class Order(Node):
    __slots__ = ("item", "descending")

    def __init__(self, item, descending):
        self.item, self.descending = item, descending

    def _sql(self, c):
        return c.sql(self.item) + (" DESC" if self.descending else "")


_AGGREGATES = ("count", "sum", "avg", "min", "max")


class Func(Node):
    """a SQL function call: fn.lower(Book.title), fn.coalesce(Book.pages, 0), fn.count(), fn.sum(Book.price)"""
    __slots__ = ("name", "args", "distinct")

    def __init__(self, name, args, distinct=False):
        self.name, self.args, self.distinct = name, args, distinct

    def _sql(self, c):
        inner = ", ".join(c.sql(a) for a in self.args) or ("*" if self.name == "count" else "")
        return "%s(%s%s)" % (self.name.upper(), "DISTINCT " if self.distinct else "", inner)


class _Fn:
    """fn.<name>(*args) is the SQL function of that name; count, sum, avg, min and max group the query.
    fn.count() is COUNT(*); fn.count(Author.books, distinct=True) is COUNT(DISTINCT ...)."""

    def __getattr__(self, name):
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise AttributeError(name)
        return lambda *args, distinct=False: Func(name, args, distinct)


fn = _Fn()


def _is_agg(x):
    if isinstance(x, Func):
        return x.name in _AGGREGATES or any(_is_agg(a) for a in x.args)
    return isinstance(x, Bin) and (_is_agg(x.lhs) or _is_agg(x.rhs))


def _agg_conv(x, c):
    """-> a function that gives an aggregate's result the same Python type on every database, or None"""
    if not isinstance(x, Func) or x.name not in _AGGREGATES:
        return None
    if x.name == "count":
        return _count
    f = c.resolve(x.args[0])[1] if x.args and type(x.args[0]) is Col else None
    if f is None:
        return None
    if x.name == "avg":  # rounded to 10 places, trailing zeros dropped: identical across databases
        if f.kind == "decimal":
            return lambda v: _decimal.Decimal(str(v)).quantize(_decimal.Decimal("1e-10")).normalize()
        return float
    return f.to_python


def _count(v):
    return int(v or 0)


class _Compiler:
    """builds SQL for one query: aliases, joins along relations, bound parameters. model is None for a query on
    a table by name: no aliases, no relation joins."""

    def __init__(self, model, db, alias="t0"):
        self.model, self.db, self.dia = model, db, db.dialect
        self.params = []
        self.base = alias
        self.joins = {}   # path tuple -> (alias, model)
        self.join_sql = []
        self.multi = False  # a join to a "many" side happened: rows may repeat

    def p(self, v):
        self.params.append(v)
        return self.dia.param(len(self.params))

    def col(self, alias, field):
        return self.dia.qcol(alias, field.column)

    def sql(self, x):
        return x._sql(self) if isinstance(x, Node) else self.p(x.pk if isinstance(x, Model) else x)

    def value(self, v, field):
        """the right-hand side of a comparison or assignment: converted as its column stores it, then bound"""
        if isinstance(v, Node):
            return v._sql(self)
        if isinstance(v, Model):
            v = v.pk
        return self.p(self.dia.to_db(field, v) if field is not None else v)

    def cond(self, x):
        if not isinstance(x, Node):
            raise TypeError("%r is not a condition" % (x,))
        return "(%s)" % x._sql(self) if isinstance(x, SQL) else x._sql(self)

    def where(self, conds):
        return " AND ".join(self.cond(x) for x in conds)

    def resolve(self, col):
        """Book.author.name -> (the SQL column, its field), joining along the way"""
        model, alias, parts = self.model, self.base, col._parts
        if col._model is not model:
            raise ValueError("%r is not a column of %s%s" % (
                col, model.__name__ if model else "a table query (name its columns: ident(\"t.col\"))",
                ": reach it through a relation" if model else ""))
        for i, name in enumerate(parts):
            last = i == len(parts) - 1
            f = model._meta.by_name.get(name)
            if f is None:  # a to-many relation: its row's primary key when the path ends here
                alias, model = self.join(parts[:i + 1])
                if last:
                    return self.col(alias, model._meta.pk), model._meta.pk
                continue
            if isinstance(f, ForeignKey) and not last:
                if i == len(parts) - 2 and parts[-1] == f.target._meta.pk.name:
                    return self.col(alias, f), f  # author.id: the local author_id column, no join
                alias, model = self.join(parts[:i + 1])
                continue
            return self.col(alias, f), f

    def join(self, parts):
        """LEFT JOIN along the relations named by parts -> (alias, model) of the last one"""
        model, alias = self.model, self.base
        q = self.dia.quote
        for i, name in enumerate(parts):
            key = tuple(parts[:i + 1])
            if key not in self.joins:
                if alias is None:
                    raise ValueError("columns of related rows are not allowed here (%s)" % ".".join(parts))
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
                else:                                    # many-to-many through the link table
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
                self.joins[key] = (a, tgt)
            alias, model = self.joins[key]
        return alias, model


class SQL(Node):
    """SQL text with :name parameters. db.sql(...) makes a statement that can run; sql(...) makes a fragment for
    use inside a query or another statement. A parameter is a value (bound), a list (one parameter per item),
    a model instance (its key), or a column, ident(...) or another fragment (put in as SQL)."""
    __slots__ = ("text", "params", "db", "model")

    def __init__(self, text, params, db=None, model=None):
        self.text, self.params, self.db, self.model = text, params, db, model

    def _sql(self, c):
        text, params = self.text, self.params
        if isinstance(text, dict):
            text = text.get(c.dia.name, text.get("*"))
            if text is None:
                raise ValueError("no SQL for %s" % c.dia.name)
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
            items = v if isinstance(v, (list, tuple)) else (v,)
            if not items:
                raise ValueError(":%s is an empty list" % name)
            out.append(", ".join(c.sql(x) for x in items))
        if len(used) != len(params):
            raise ValueError("%s not in the SQL" % ", ".join(sorted(":" + n for n in set(params) - used)))
        return "".join(out)

    def sql(self, db=None):
        """-> (SQL, params) as the database gets them"""
        db = db or self.db
        if db is None:
            raise TypeError("sql(...) is a fragment: a statement to run comes from db.sql(...)")
        c = _Compiler(None, db, None)
        return self._sql(c), c.params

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
        """-> the only row. No row raises NotFound, more than one MultipleFound."""
        rows = self.all()
        if len(rows) != 1:
            raise (MultipleFound if rows else NotFound)("one(): the query returned %d rows" % len(rows))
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


class Ident(Node):
    """ident("books.title"): a table or column name that comes from a variable, checked and quoted"""
    __slots__ = ("name",)

    def __init__(self, name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", name):
            raise ValueError("%r is not a table or column name" % (name,))
        self.name = name

    def _sql(self, c):
        return ".".join(c.dia.quote(p) for p in self.name.split("."))


def sql(text, **params):
    """a piece of SQL for use inside a query: Book.where(sql("lower(:c) = :t", c=Book.title, t="go")),
    select(Book.title, n=sql("row_number() OVER (ORDER BY price)")), order(sql("random()"))"""
    return SQL(text, params)


def ident(name):
    """a checked, quoted name: db.sql("SELECT * FROM :t ORDER BY :c", t=ident(table), c=ident(column))"""
    return Ident(name)


# =====================================================================================================
# Query
# =====================================================================================================
# Names in a table query are checked and quoted, never pasted in: "col", "t.col", "t.*", "*", and with an alias
# "books b", "b.title AS t". SQL beyond that goes in as a sql("...") fragment.
_REF = re.compile(r"\s*(\*|[A-Za-z_]\w*(?:\.(?:\*|[A-Za-z_]\w*))?)(?:\s+(?:[Aa][Ss]\s+)?([A-Za-z_]\w*))?\s*")
_ON = re.compile(r"\s*([\w.]+)\s*=\s*([\w.]+)\s*")


def _ref(dia, s, aliased=False):
    m = _REF.fullmatch(s) if isinstance(s, str) else None
    if m is None or (m.group(2) and (not aliased or m.group(1).endswith("*"))):
        raise ValueError("%r is not a %sname (other SQL goes in as sql(...))" % (s, "table or column " if aliased
                                                                                 else "column "))
    out = ".".join(p if p == "*" else dia.quote(p) for p in m.group(1).split("."))
    return out + (" " + dia.quote(m.group(2)) if m.group(2) else "")  # no AS: Oracle refuses it for tables


def _name(dia, s):
    if not isinstance(s, str) or not re.fullmatch(r"[A-Za-z_]\w*", s):
        raise ValueError("%r is not a column name" % (s,))
    return dia.quote(s)


def _order_key(order):
    """a hashable key for an ordering, or None when it is not plain columns"""
    out = []
    for k in order:
        desc = isinstance(k, Order)
        col = k.item if desc else k
        if type(col) is not Col:
            return None
        out.append((col._parts, desc and k.descending))
    return tuple(out)


class Query:
    """the rows of a model (Book.where(...)) or of a table (db.table("books")), under construction. where(),
    order(), limit() and the like each return a new Query, so a half-built one can be reused. Nothing reaches
    the database until a call that asks for rows (all, first, one, scalar, count, exists, or a for loop) or a
    write (update, delete, insert, upsert). A model query gives model instances, and dicts after select();
    a table query gives dicts."""
    _where = _having = _order = _joins = _group = _include = ()
    _select = None      # (columns, named columns) once select() was called
    _limit = None
    _offset = 0
    _distinct = _every = _lazy = False
    _cache = None       # rows loaded ahead by include(), for author.books
    _related = None     # (foreign key, parent) of author.books: create() fills the key in

    def __init__(self, model=None, db=None, table=None):
        self.model, self._dbobj, self._table = model, db, table

    @property
    def db(self):
        return _db(self._dbobj, self.model)

    def _clone(self, **kw):
        q = type(self).__new__(type(self))
        q.__dict__.update(self.__dict__)
        q._cache = None
        q.__dict__.update(kw)
        return q

    def __bool__(self):
        raise TypeError("a query has no truth value: ask .exists(), or load the rows with .all()")

    def __getitem__(self, name):
        """books["price"]: a column of a table query, for conditions: books.where(books["price"] < 20)"""
        if self.model is not None:
            raise TypeError("a model's columns are on the model: %s.%s" % (self.model.__name__, name))
        m = _REF.fullmatch(self._table)
        return Ident("%s.%s" % (m.group(2) or m.group(1), name))

    def _c(self, name):
        return Ident(name) if self.model is None else _col(self.model, name)

    # -- building -------------------------------------------------------------------
    def using(self, db):
        """run on this database instead of the one the model is bound to"""
        return self._clone(_dbobj=db)

    def where(self, *conds, **equal):
        """where(Book.price < 20, Book.author.name.contains("ann")): every condition must hold. name=value is
        short for an equality: where(author=ann, active=True). Conditions combine with | & ~."""
        for x in conds:
            if not isinstance(x, Node):
                raise TypeError("where() takes conditions such as Book.price < 20, and name=value pairs: got %r" % (x,))
        if equal:
            conds += tuple(Cmp("=", self._c(k), v) for k, v in equal.items())
        return self._clone(_where=self._where + conds) if conds else self

    def all_rows(self):
        """say that the next update() or delete() means every row: Book.where().all_rows().delete()"""
        return self._clone(_every=True)

    def order(self, *keys):
        """order(Book.title, -Book.price); a name of select() also works: order("-n")"""
        return self._clone(_order=keys)

    def limit(self, n):
        return self._clone(_limit=int(n))

    def offset(self, n):
        return self._clone(_offset=int(n))

    def distinct(self):
        return self._clone(_distinct=True)

    def select(self, *columns, **named):
        """choose the columns: rows then come back as dicts. select(Book.title, author=Book.author.name).
        With an aggregate the rest groups the rows: select(Book.author.name, n=fn.count(), top=fn.max(Book.price))."""
        for x in columns:
            if isinstance(x, (Func, Bin)):
                raise TypeError("give the %s a name: select(name=...)" % ("function" if isinstance(x, Func) else "expression"))
        if self.model is not None and not columns and not named:  # select(): every column of the model
            columns = tuple(f.col for f in self.model._meta.fields)
        return self._clone(_select=(columns, named))

    def group(self, *columns):
        """GROUP BY these, when it is not simply the columns of select() that are not aggregates"""
        return self._clone(_group=self._group + columns)

    def having(self, *conds):
        """conditions on the groups: having(fn.count() > 1)"""
        return self._clone(_having=self._having + conds)

    def join(self, table, on, how="JOIN"):
        """a table query joins by name: db.table("books b").join("authors a", on="a.id = b.author_id").
        on is "left = right" between two columns, or any condition."""
        if self.model is not None:
            raise TypeError("a model query joins along its relations by itself: %s.<relation>.<column>" % self.model.__name__)
        if isinstance(table, Query):
            table = table._table
        return self._clone(_joins=self._joins + ((how, table, on),))

    def left_join(self, table, on):
        return self.join(table, on, "LEFT JOIN")

    def lazy(self):
        """let the rows of this query load a related row when it is first read (book.author): one query each,
        which is fine for one row and slow in a loop over many"""
        return self._clone(_lazy=True)

    def include(self, *relations):
        """load related rows with the query: include(Book.author) joins the author in; include(Author.books)
        and include(Book.tags) load them with one more query. book.author and author.books then cost nothing."""
        out = []
        for r in relations:
            if type(r) is not Col or r._model is not self.model or _reach(r._model, r._parts) is None:
                raise TypeError("include() takes relations of %s, not %r" % (
                    self.model.__name__ if self.model else "a model", r))
            out.append(r._parts)
        return self._clone(_include=self._include + tuple(out))

    # -- SQL ----------------------------------------------------------------------------
    def _included(self):
        """-> (foreign-key paths to join in, to-many relations to load after)"""
        joined, after = [], []
        for parts in self._include:
            model = self.model
            for name in parts:
                f = model._meta.by_name.get(name)
                if not isinstance(f, ForeignKey):
                    break
                model = f.target
            else:
                joined.append(parts)
                continue
            if len(parts) != 1:
                raise ValueError("include(%s): a to-many relation is loaded one step from the model" % ".".join(parts))
            after.append(parts[0])
        return joined, after

    def _model_columns(self, comp):
        meta = self.model._meta
        key = (self.model, comp.base)  # by model, not table: a table frozen in a migration has other columns
        cols = comp.dia._qc.get(key)
        if cols is None:
            cols = comp.dia._qc[key] = [comp.col(comp.base, f) for f in meta.fields]
        cols = list(cols)
        for parts in self._included()[0]:
            for i in range(len(parts)):
                alias, m = comp.join(parts[:i + 1])
                cols += [comp.col(alias, tf) for tf in m._meta.fields]
        return cols

    def _item(self, comp, x):
        """a select/group/order entry that is a name -> its node, or None for a table's "b.title AS t" """
        if not isinstance(x, str):
            return x
        return _col(self.model, x) if self.model is not None else None

    def _selected(self, comp):
        """-> (column SQL, a converter or None per column, the entries to group by when there is an aggregate)"""
        dia = comp.dia
        columns, named = self._select
        cols, convs, plain, agg = [], [], [], False
        for x in columns:
            node = self._item(comp, x)
            if node is None:
                cols.append(_ref(dia, x, True))
                convs.append(None)
                plain.append(_REF.fullmatch(x).group(1))
            elif type(node) is Col:
                sql, f = comp.resolve(node)
                cols.append(sql if f.attr == f.column else "%s %s" % (sql, dia.quote(f.attr)))
                convs.append(f.to_python)
                plain.append(node)
            else:
                cols.append(comp.sql(node))
                convs.append(None)
                plain.append(node)
        for name, x in named.items():
            if not isinstance(x, Node):
                raise TypeError("select(%s=...) takes a column, a function or sql(...), not %r" % (name, x))
            cols.append("%s %s" % (comp.sql(x), _name(dia, name)))
            if _is_agg(x):
                agg = True
                convs.append(_agg_conv(x, comp))
            else:
                convs.append(comp.resolve(x)[1].to_python if type(x) is Col else None)
                plain.append(x)
        return cols or ["*"], convs, plain if agg else ()

    def _expr(self, comp, x):
        """the SQL of a group or order entry"""
        if isinstance(x, str):
            desc = x.startswith("-")
            name = x[1:] if desc else x
            if self._select is not None and name in self._select[1]:
                out = _name(comp.dia, name)
            elif self.model is not None:
                out = comp.resolve(_col(self.model, name))[0]
            else:
                out = _ref(comp.dia, name)
            return out + (" DESC" if desc else "")
        return comp.sql(x)

    def _from(self, comp):
        dia = comp.dia
        if self.model is not None:
            return "%s %s" % (dia.quote(self.model._meta.table), comp.base)
        out = _ref(dia, self._table, True)
        for how, table, on in self._joins:
            if isinstance(on, str):
                m = _ON.fullmatch(on)
                if m is None:
                    raise ValueError('join on=%r: write "left = right" with two column names, or pass a condition' % on)
                cond = "%s = %s" % (_ref(dia, m.group(1)), _ref(dia, m.group(2)))
            else:
                cond = comp.cond(on)
            out += " %s %s ON %s" % (how, _ref(dia, table, True), cond)
        return out

    def _compile(self, comp, what=None):
        """-> (the SELECT, a converter per column or None). what replaces the columns (count, keys)."""
        dia = comp.dia
        convs, plain = None, ()
        if what is not None:
            cols = what
        elif self._select is not None:
            cols, convs, plain = self._selected(comp)
        else:
            cols = self._model_columns(comp) if self.model is not None else ["*"]
        frm = self._from(comp)  # everything below is compiled in the order it stands in the SQL: so do the parameters
        where = comp.where(self._where)
        group = [self._expr(comp, g) for g in (self._group or plain)]
        having = comp.where(self._having)
        order = [self._expr(comp, k) for k in self._order]
        sql = "SELECT %s%s FROM %s" % ("DISTINCT " if self._distinct else "", ", ".join(cols), frm)
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        if group:
            sql += " GROUP BY " + ", ".join(group)
        if having:
            sql += " HAVING " + having
        if order:
            sql += " ORDER BY " + ", ".join(order)
        return dia.limit(sql, self._limit, self._offset, bool(order)), convs

    def sql(self):
        """-> (SQL, params) this query would run, for debugging and tests"""
        comp = _Compiler(self.model, self.db, "t0" if self.model is not None else None)
        return self._compile(comp)[0], comp.params

    def _plain(self):
        """a query without select(), group() or joins by name: one whose rows are the table's own"""
        return self._select is None and not self._group and not self._having and not self._joins

    # -- reading ------------------------------------------------------------------------
    def _rows(self):
        """run a query whose rows are dicts -> (column names, rows as lists, converted)"""
        db = self.db
        comp = _Compiler(self.model, db, "t0" if self.model is not None else None)
        sql, convs = self._compile(comp)
        res = db._execute(sql, comp.params)
        if convs is None:  # a table query without select(): the types of a model on that table, where there is one
            by_col = _table_fields(db, [self._table] + [t for _, t, _ in self._joins])
            convs = [by_col.get(c) for c in res.columns]
        if any(convs):
            for r in res.rows:
                for i, c in enumerate(convs):
                    if c is not None and (r[i] is not None or c is _count):
                        r[i] = c(r[i])
        return res

    def all(self):
        """-> every row, as a list"""
        if self._cache is not None:
            return list(self._cache)
        if self.model is None or self._select is not None:
            return _dicts(self._rows())
        if not self._plain():
            raise TypeError("group() and having() need select(): say which columns the groups give")
        return self._fetch()

    def __iter__(self):
        return iter(self.all())

    def _fetch(self):
        db = self.db
        dia = db.dialect
        model = self.model
        joined, after = self._included()
        # Queries of one shape (same conditions, order and slice; only the compared values differ) share their SQL.
        leaves = []
        key = tuple(x._key(leaves) for x in self._where)
        okey = _order_key(self._order)
        hit = None
        if None not in key and okey is not None:
            key = (model, key, okey, self._limit, self._offset, self._distinct, tuple(joined))
            hit = dia._sql.get(key)
        else:
            key = None
        if hit:
            sql, fields = hit
            res = db._execute(sql, [dia.to_db(f, x.rhs) for f, x in zip(fields, leaves)])
        else:
            comp = _Compiler(model, db)
            sql, _ = self._compile(comp)
            if key is not None and hit is None:
                if len(dia._sql) >= 512:  # every distinct LIMIT and OFFSET is a shape of its own
                    dia._sql.clear()
                dia._sql[key] = (sql, [comp.resolve(x.lhs)[1] for x in leaves])
            res = db._execute(sql, comp.params)
        meta = model._meta
        attrs = meta.attrs
        convs = _converters(meta, dia)
        if not joined:  # the common case: nothing per row but the object itself
            out = [_hydrate(model, db, attrs, r, convs) for r in res.rows]
        else:
            out = []
            n = len(attrs)
            for r in res.rows:
                obj = _hydrate(model, db, attrs, r, convs)
                off = n
                for parts in joined:  # nested objects from the joined columns
                    parent, m = obj, model
                    for name in parts:
                        f = m._meta.by_name[name]
                        m = f.target
                        tm = m._meta
                        k = len(tm.fields)
                        chunk = r[off:off + k]
                        off += k
                        if parent is not None:
                            child = None if chunk[0] is None else _hydrate(m, db, tm.attrs, chunk, _converters(tm, dia))
                            parent.__dict__.setdefault("_cache", {})[f.name] = child
                            parent = child
                out.append(obj)
        if after and out:
            self._load_many(out, after)
        if self._lazy:
            for o in out:
                o.__dict__["_lazy"] = True
        return out

    def _load_many(self, objs, names):
        meta = self.model._meta
        for name in names:
            groups = {o.pk: [] for o in objs}
            if name in meta.reverse:  # one query for all children
                rf = meta.reverse[name]
                for child in Query(rf.model, self._dbobj).where(rf.col.in_(groups)).order(rf.model._meta.pk.col):
                    groups[child.__dict__[rf.attr]].append(child)
            else:  # many-to-many: one query through the link table
                m = meta.m2m.get(name) or meta.m2m_reverse[name]
                th = m.through
                near, far = (m.src, m.dst) if name in meta.m2m else (m.dst, m.src)
                for link in Query(th, self._dbobj).where(near.col.in_(groups)).include(far.col).order(th._meta.pk.col):
                    groups[link.__dict__[near.attr]].append(link.__dict__["_cache"][far.name])
            for o in objs:
                o.__dict__.setdefault("_prefetch", {})[name] = groups[o.pk]

    def first(self):
        """-> the first row, or None when there is none. A model query without order() goes by primary key."""
        if self._cache is not None:
            return self._cache[0] if self._cache else None
        q = self
        if self.model is not None and not self._order and self._plain():
            q = self.order(self.model._meta.pk.col)
        rows = q.limit(1).all()
        return rows[0] if rows else None

    def one(self):
        """-> the only row. No row raises NotFound, more than one MultipleFound."""
        rows = self._clone(_limit=2).all()
        if len(rows) == 1:
            return rows[0]
        what = self.model.__name__ if self.model is not None else "row"
        if rows:
            raise getattr(self.model, "MultipleFound", MultipleFound)("more than one %s matches" % what)
        raise getattr(self.model, "NotFound", NotFound)("no %s matches" % what)

    def get(self, *conds, **equal):
        """Book.get(7): the row with this primary key. Book.get(email=e) or Book.get(Book.email == e): the only
        row that matches. No row raises NotFound, more than one MultipleFound."""
        if len(conds) == 1 and not isinstance(conds[0], Node):
            if self.model is None:
                raise TypeError("a table query does not know its key: get(id=...)")
            conds = (Cmp("=", self.model._meta.pk.col, conds[0]),)
        return self.where(*conds, **equal).one()

    def scalar(self):
        """-> the first column of the first row, or None when there is no row: select(n=fn.count()).scalar()"""
        if self.model is not None and self._select is None:
            raise TypeError("scalar() needs select(): say which column")
        rows = self.limit(1)._rows().rows
        return rows[0][0] if rows else None

    def count(self):
        """-> how many rows the query gives"""
        if self._cache is not None:
            return len(self._cache)
        db = self.db
        comp = _Compiler(self.model, db, "t0" if self.model is not None else None)
        if not self._plain() or self._limit is not None or self._offset or self._distinct:
            q = self._clone(_include=())
            if self._limit is None and not self._offset:
                q._order = ()
            inner = q._compile(comp, ["1"] if self._select is None and not self._distinct else None)[0]
            return int(db._execute("SELECT COUNT(*) FROM (%s) sub" % inner, comp.params).rows[0][0])
        where = comp.where(self._where)
        what = "COUNT(*)"
        if comp.multi:  # joined to a "many" side: count each row of this model once
            what = "COUNT(DISTINCT %s)" % comp.col(comp.base, self.model._meta.pk)
        sql = "SELECT %s FROM %s" % (what, self._from(comp))
        if comp.join_sql:
            sql += " " + " ".join(comp.join_sql)
        if where:
            sql += " WHERE " + where
        return int(db._execute(sql, comp.params).rows[0][0])

    def exists(self):
        """-> whether the query gives at least one row"""
        if self._cache is not None:
            return bool(self._cache)
        if not self._plain():
            return bool(self.limit(1)._rows().rows)
        comp = _Compiler(self.model, self.db, "t0" if self.model is not None else None)
        sql, _ = self._clone(_limit=1, _order=(), _include=())._compile(comp, ["1"])
        return bool(self.db._execute(sql, comp.params).rows)

    # -- writing ------------------------------------------------------------------------
    def create(self, **values):
        """insert one row -> the saved instance: Book.create(title="Go", author=ann)"""
        self._needs_model("create")
        if self._related:
            f, parent = self._related
            values.setdefault(f.name, parent)
        return self.model(**values).save(self._dbobj)

    def insert(self, *rows, **row):
        """insert rows, in one transaction. A model takes instances or dicts and returns the saved instances,
        their keys filled in: Book.insert(Book(title="a"), {"title": "b"}). A table takes dicts or name=value
        and returns the number of rows written: db.table("tags").insert({"name": "a"}, {"name": "b"})."""
        rows += (row,) if row else ()
        if not rows:
            raise ValueError("insert: no rows")
        db = self.db
        if self.model is not None:
            objs = [self.model(**r) if isinstance(r, dict) else r for r in rows]
            for o in objs:
                if type(o) is not self.model:
                    raise TypeError("insert() takes %s instances or dicts, not %r" % (self.model.__name__, o))
                o._fill_auto()
                o.full_clean()
            with db.transaction():
                _insert(db, self.model._meta, objs)
            return objs
        dia = db.dialect
        table = _ref(dia, self._table)
        stmts = []
        for r in rows:
            if not r:
                raise ValueError("insert: an empty row")
            cols = [_name(dia, c) for c in r]
            ph = [dia.param(i + 1) for i in range(len(cols))]
            stmts.append(("INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(cols), ", ".join(ph)),
                          [v.pk if isinstance(v, Model) else v for v in r.values()]))
        if len(stmts) == 1:
            return db._execute(*stmts[0]).rowcount
        with db.transaction():
            return sum(db._execute(*s).rowcount for s in stmts)

    def upsert(self, values, /, *, conflict, update=None):
        """one statement: insert the row, or update the row that is already there. conflict names the columns
        of a unique key that decide "already there"; update names the columns a match changes (default: those
        given, except the conflict columns; () changes none). A model checks that the conflict columns are a
        unique key of it: the primary key, a unique column, or a __unique_together__ group.
        Author.upsert({"email": e, "name": n}, conflict=[Author.email]) -> the row as it is now.
        db.table("tags").upsert({"name": "a"}, conflict=["name"]) -> the number of rows written."""
        db = self.db
        dia = db.dialect
        q = dia.quote
        if not conflict:
            raise ValueError("upsert: conflict= names at least one column")
        if self.model is None:
            upd = [c for c in values if c not in conflict] if update is None else update
            cols = [_name(dia, c) for c in values]
            return db._execute(dia.upsert(_ref(dia, self._table), cols, [dia.param(i + 1) for i in range(len(cols))],
                                          [_name(dia, c) for c in conflict], [_name(dia, c) for c in upd]),
                               [v.pk if isinstance(v, Model) else v for v in values.values()]).rowcount
        model = self.model
        meta = model._meta
        on = [self._field(c) for c in conflict]
        key = {f.attr for f in on}
        if not (key == {meta.pk.attr} or len(on) == 1 and on[0].unique
                or any(key == {meta.by_name[n].attr for n in g} for g in meta.unique_together)):
            raise ValueError("upsert: %s has no unique key on (%s): the database could not tell which row is "
                             "already there" % (model.__name__, ", ".join(f.name for f in on)))
        obj = model(**values)
        obj._fill_auto()
        obj.full_clean()
        if update is None:
            given = {meta.by_name[k].attr for k in values}
            upd = [f for f in meta.fields if not f.primary_key and not any(f is o for o in on)
                   and (f.attr in given or (isinstance(f, DateTime) and f.auto_now))]
        else:
            upd = [self._field(c) for c in update]
        d = obj.__dict__
        fields = [f for f in meta.fields if not (isinstance(f, AutoField) and d.get(f.attr) is None)]
        db._execute(dia.upsert(q(meta.table), [q(f.column) for f in fields], [dia.param(i + 1) for i in range(len(fields))],
                               [q(f.column) for f in on], [q(f.column) for f in upd]),
                    [dia.to_db(f, d.get(f.attr)) for f in fields])
        # read it back: only this is the same on every database (RETURNING, OUTPUT and lastrowid all differ)
        return Query(model, self._dbobj).where(*(Cmp("=", f.col, d[f.attr]) for f in on)).one()

    def _needs_model(self, what):
        if self.model is None:
            raise TypeError("%s() is for model queries" % what)

    def _field(self, c):
        """a column of this model, given as Book.title or "title" -> its field"""
        meta = self.model._meta
        if type(c) is Col and c._model is self.model and len(c._parts) == 1:
            c = c._parts[0]
        f = meta.by_name.get(c) if isinstance(c, str) else None
        if f is None:
            raise ValueError("%r is not a column of %s" % (c, self.model.__name__))
        return f

    def _guard(self, what):
        if not self._where and self._limit is None and not self._every:
            raise ValueError("%s() without a condition would change every row: add where(...), or say so with "
                             ".all_rows().%s()" % (what, what))
        if self.model is None and not (self._plain() and self._limit is None and not self._offset):
            raise TypeError("%s() on a table query takes where() only" % what)

    def _pk_subquery(self, comp):
        """SELECT pk FROM (SELECT t0.pk ... WHERE ...) sub -- the double wrap keeps MySQL happy"""
        meta = self.model._meta
        inner = self._clone(_include=(), _order=() if self._limit is None and not self._offset else self._order) \
            ._compile(comp, [comp.col(comp.base, meta.pk)])[0]
        return "SELECT %s FROM (%s) sub" % (comp.dia.quote(meta.pk.column), inner)

    def _update_values(self, values):
        db = self.db
        dia = db.dialect
        meta = self.model._meta
        sets_comp = _Compiler(self.model, db, alias=None)
        sets = ["%s = %s" % (dia.quote(f.column), sets_comp.value(v, f)) for f, v in values.items()]
        if not sets:
            return 0
        comp = _Compiler(self.model, db)
        comp.params = sets_comp.params  # placeholders continue numbering after the SET values
        sql = "UPDATE %s SET %s WHERE %s IN (%s)" % (dia.quote(meta.table), ", ".join(sets),
                                                     dia.quote(meta.pk.column), self._pk_subquery(comp))
        return db._execute(sql, comp.params).rowcount

    def update(self, values=None, /, **more):
        """change the rows the query matches -> how many. Values may compute from columns:
        Book.where(author=ann).update(price=Book.price * 2). The query needs a condition, or all_rows()."""
        self._guard("update")
        values = dict(values or {}, **more)
        if not values:
            raise ValueError("update: nothing to set")
        if self.model is None:
            comp = _Compiler(None, self.db, None)
            dia = comp.dia
            sets = ", ".join("%s = %s" % (_name(dia, k), comp.value(v, None)) for k, v in values.items())
            sql = "UPDATE %s SET %s" % (_ref(dia, self._table), sets)
            where = comp.where(self._where)
            return self.db._execute(sql + (" WHERE " + where if where else ""), comp.params).rowcount
        meta = self.model._meta
        out = {}
        for k, v in values.items():
            f = meta.by_name.get(k)
            if f is None or f.primary_key:
                raise ValueError("cannot update %r on %s" % (k, self.model.__name__))
            if not isinstance(v, Node):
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
            out[f] = v
        for f in meta.fields:
            if isinstance(f, DateTime) and f.auto_now and f not in out:
                now = _dt.datetime.now(_UTC)
                out[f] = now if f.tz else now.replace(tzinfo=None)
        return self._update_values(out)

    def delete(self):
        """delete the rows the query matches -> how many (the database's foreign keys handle cascades).
        The query needs a condition, or all_rows()."""
        self._guard("delete")
        db = self.db
        dia = db.dialect
        if self.model is None:
            comp = _Compiler(None, db, None)
            where = comp.where(self._where)
            return db._execute("DELETE FROM %s%s" % (_ref(dia, self._table), " WHERE " + where if where else ""),
                               comp.params).rowcount
        meta = self.model._meta
        comp = _Compiler(self.model, db)
        sql = "DELETE FROM %s WHERE %s IN (%s)" % (dia.quote(meta.table), dia.quote(meta.pk.column),
                                                   self._pk_subquery(comp))
        return db._execute(sql, comp.params).rowcount


def _table_fields(db, tables):
    """column name -> its converter, from the models bound to db on these tables; a name two of them share
    is left alone"""
    by_table = {m._meta.table: m for m in db.models}
    out, seen = {}, set()
    for t in tables:
        m = by_table.get(_REF.fullmatch(t).group(1)) if isinstance(t, str) and _REF.fullmatch(t) else None
        for f in m._meta.fields if m is not None else ():
            if f.column in seen:
                out.pop(f.column, None)
            else:
                seen.add(f.column)
                out[f.column] = f.to_python
    return out


class M2MQuery(Query):
    """book.tags / tag.books: a Query plus the links themselves: add, remove, set, clear"""
    _link = None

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
        return th, near, far, obj, Query(th, self._dbobj).where(near.col == obj.pk)

    def add(self, *objs):
        th, near, far, obj, links = self._ends()
        ids = list(dict.fromkeys(self._ids(objs)))
        if not ids:
            return
        with self.db.transaction():
            have = {l.__dict__[far.attr] for l in links.where(far.col.in_(ids))}
            new = [th(**{near.attr: obj.pk, far.attr: i}) for i in ids if i not in have]
            if new:
                _insert(self.db, th._meta, new)
        obj.__dict__.get("_prefetch", {}).clear()

    def remove(self, *objs):
        th, near, far, obj, links = self._ends()
        ids = self._ids(objs)
        if ids:
            links.where(far.col.in_(ids)).delete()
        obj.__dict__.get("_prefetch", {}).clear()

    def clear(self):
        self._ends()[4].delete()
        self._link[2].__dict__.get("_prefetch", {}).clear()

    def set(self, objs):
        th, near, far, obj, links = self._ends()
        want = list(dict.fromkeys(self._ids(objs)))
        with self.db.transaction():
            have = {l.__dict__[far.attr] for l in links}
            gone = [i for i in have if i not in set(want)]
            if gone:
                links.where(far.col.in_(gone)).delete()
            new = [th(**{near.attr: obj.pk, far.attr: i}) for i in want if i not in have]
            if new:
                _insert(self.db, th._meta, new)
        obj.__dict__.get("_prefetch", {}).clear()

    def create(self, **values):
        with self.db.transaction():
            o = self.model(**values).save(self._dbobj)
            self.add(o)
        return o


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
    return {m.name: bool(m.ran) for m in Query(_AppliedMigration, db)}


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
                    raise Conflict("migration %s breaks foreign keys: %r" % (name, bad[:5]))
            if up:
                _AppliedMigration(name=name).save(db)
            else:
                Query(_AppliedMigration, db).where(name=name).delete()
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
                raise DbError("another migration run still holds the lock after %g s" % MIGRATION_LOCK_WAIT)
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

