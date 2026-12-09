"""db: a database connection and raw SQL, with no ORM.

    from hayabusa.db import Database
    db = Database("postgresql://user:pass@localhost/app")    # or sqlite:///app.db, mysql://..., mssql://..., oracle://...
    db.query("SELECT title FROM books WHERE price < :max", max=20)   # -> [{"title": "Go"}]
    db.query_one("SELECT * FROM books WHERE id = :id", id=1)        # -> dict or None
    db.query_value("SELECT COUNT(*) FROM books")                    # -> 3
    db.execute("UPDATE books SET price = :p WHERE id = :id", p=10, id=1)  # -> rows changed
    with db.transaction():
        ...

hayabusa.orm builds on this module: its models run on a Database, bound with db.bind([Author, Book]).

Drivers: SQLite uses the stdlib sqlite3. PostgreSQL needs psycopg 3, MySQL/MariaDB needs PyMySQL
(or mysqlclient), SQL Server needs pyodbc, Oracle needs python-oracledb. Every value is sent as a bound parameter.
"""
import contextlib
import datetime as _dt
import json as _json
import os
import re
import threading
import time
from urllib.parse import parse_qsl, unquote, urlsplit

__all__ = ["Database", "Result", "DatabaseError", "IntegrityError", "MultipleObjectsReturned"]


class DatabaseError(Exception):
    pass


class IntegrityError(DatabaseError):
    """unique, foreign key, not-null or check constraint violated"""


class MultipleObjectsReturned(Exception):
    pass


FAIL_FAST_SECONDS = 2.0  # after a failed connect, fail at once for this long instead of waiting again
_UTC = _dt.timezone.utc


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
        from .orm import _with_links  # only models call bind, so the ORM is loaded already
        models = list(models)
        for m in _with_links(models):
            m._meta.db = self
        self.models += [m for m in models if m not in self.models]

    def query(self, sql, **params):
        """run a query with named parameters -> every row, as a dict:
        db.query("SELECT * FROM books WHERE author_id = :a AND price < :p", a=ann, p=20). Every value is
        sent bound, never pasted into the SQL. A model instance stands for its primary key; a list or tuple
        expands to one parameter per item, for IN (:ids)."""
        res = self._named(sql, params)
        if len(set(res.columns)) != len(res.columns):
            raise ValueError("query: two result columns are named alike: give them aliases (AS ...)")
        return [dict(zip(res.columns, r)) for r in res.rows]

    def query_one(self, sql, **params):
        """-> the only row as a dict, or None when there is none. More than one row raises
        MultipleObjectsReturned."""
        rows = self.query(sql, **params)
        if len(rows) > 1:
            raise MultipleObjectsReturned("query_one: the query returned %d rows" % len(rows))
        return rows[0] if rows else None

    def query_value(self, sql, **params):
        """-> the only value of the only row (SELECT COUNT(*) ...), or None when there is no row"""
        res = self._named(sql, params)
        if len(res.rows) > 1:
            raise MultipleObjectsReturned("query_value: the query returned %d rows" % len(res.rows))
        if len(res.columns) != 1:
            raise ValueError("query_value: the query returns %d columns, not 1" % len(res.columns))
        return res.rows[0][0] if res.rows else None

    def execute(self, sql, **params):
        """run a statement with named parameters (UPDATE, INSERT, DELETE, DDL) -> the number of rows it changed"""
        return self._named(sql, params).rowcount

    def _named(self, sql, params):
        parts = _parsed.get(sql)
        if parts is None:
            if len(_parsed) >= 512:
                _parsed.clear()
            parts = _parsed[sql] = _parse_named(sql)
        out, args, used = [], [], set()
        for text, name in parts:
            out.append(text)
            if name is None:
                continue
            if name not in params:
                raise ValueError("no value for :%s" % name)
            used.add(name)
            v = params[name]
            items = v if isinstance(v, (list, tuple)) else (v,)
            if not items:
                raise ValueError(":%s is an empty list" % name)
            ph = []
            for x in items:
                args.append(x.pk if getattr(x, "_meta", None) is not None else x)  # a model instance -> its pk
                ph.append(self.dialect.param(len(args)))
            out.append(", ".join(ph))
        if len(used) != len(params):
            raise ValueError("%s not in the SQL" % ", ".join(sorted(":" + n for n in set(params) - used)))
        return self._execute("".join(out), args)

    def execute_raw(self, sql):
        c = self._conn()
        try:
            cur = c.cursor()
            cur.execute(sql)
            cur.close()
        finally:
            self._release()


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
