"""Database: connections (max_connections per process, or one per thread), execution, transactions"""
import contextlib
import functools
import logging
import os
import re
import sys
import threading
import time
import typing
import weakref
from urllib.parse import parse_qsl, unquote, urlsplit

from .dialects import MySQLDialect, PostgresDialect, SQLiteDialect
from .errors import Conflict, DbError, Unavailable

FAIL_FAST_SECONDS = 2.0  # after a failed connect, fail at once for this long instead of waiting again
IDLE_PING = 30.0  # seconds a connection may sit idle before its next use checks that it still answers
log = logging.getLogger("hayabusa")
MAX_CONNECTIONS = 64  # default connections per server, split across its workers: see docs/database.md


def _default_max():
    """MAX_CONNECTIONS / workers, at least 1: serve() sets HAYABUSA_WORKERS before it starts them, so 4 workers
    open 64 in all, not 4 x 64, and stay under PostgreSQL's default limit of 100"""
    try:
        workers = int(os.environ.get("HAYABUSA_WORKERS", 1))
    except ValueError:
        workers = 1
    return max(1, MAX_CONNECTIONS // max(1, workers))


class Result:
    __slots__ = ("columns", "rows", "rowcount", "lastrowid")

    def __init__(self, columns, rows, rowcount, lastrowid=None):
        self.columns, self.rows, self.rowcount, self.lastrowid = columns, rows, rowcount, lastrowid


class _Held:
    """one thread's connection. busy counts the statements, transactions and pins using it right now.
    With max_connections, free holds one token while the connection is idle: the owner and a thread that
    would take it over both pop it (atomic), so the owner's common case needs no lock."""
    __slots__ = ("c", "busy", "thread", "free", "used", "pid", "__weakref__")

    def __init__(self):
        self.pid = os.getpid()
        self.c, self.busy, self.thread, self.free = None, 0, threading.current_thread(), []
        self.used = time.monotonic()  # when the connection was last opened or released

    def __del__(self):
        # Last resort when a pool or a thread-local holder is discarded. During
        # fork, closing a parent's driver connection would terminate its session.
        try:
            if self.c is not None and self.pid == os.getpid():
                self.c.close()
        except Exception:
            pass


def _take(h):
    try:
        return h.free.pop()
    except IndexError:
        return False


def _weak_hook(obj, name):
    """a fork hook that calls obj.name() while obj exists, without keeping obj alive"""
    ref = weakref.ref(obj)

    def hook():
        o = ref()
        if o is not None:
            getattr(o, name)()
    return hook


class Database:
    """one database: a URL, a dialect, and up to max_connections connections shared by its threads"""

    def __init__(self, url: str, **options: typing.Any) -> None:
        u = urlsplit(url)
        self.url = url
        self.scheme = u.scheme.split("+")[0]
        self.options = dict(parse_qsl(u.query), **options)
        self._tl = threading.local()
        # per process; 0 = one per thread, no limit. SQLite has no server whose connection limit a burst could exhaust
        self._auto_max = "max_connections" not in self.options and self.scheme != "sqlite"
        self._max = _default_max() if self._auto_max else int(self.options.get("max_connections", 0))
        self._waiters = 0  # threads in the slow path of _conn(), which _release() must wake
        self._wait = float(self.options.get("pool_timeout", 5))
        self._cv = threading.Condition()
        self._held = set()  # with max_connections: the threads that hold (or are opening) a connection
        self.models = []  # the models bound to this database, in the order bind() got them
        self._down_until = 0.0
        self._all = weakref.WeakSet()  # every thread's _Held, so a fork can keep all their connections
        self._keep = None
        if hasattr(os, "register_at_fork"):  # a forked worker must not talk on its parent's connection
            # weakly: a strong reference here kept every Database (and its connections) alive forever
            os.register_at_fork(before=_weak_hook(self, "_before_fork"), after_in_parent=_weak_hook(self, "_after_fork"),
                                after_in_child=_weak_hook(self, "_forget"))
        self._u = u
        # -> True while a transaction is open on a connection: read from the driver, no round trip
        self._in_tx = (_pg_in_tx if self.scheme in ("postgresql", "postgres") else
                       _sqlite_in_tx if self.scheme == "sqlite" else _mysql_in_tx)
        dialects = {"postgresql": PostgresDialect, "postgres": PostgresDialect, "sqlite": SQLiteDialect,
                    "mysql": MySQLDialect, "mariadb": MySQLDialect}
        if self.scheme not in dialects:
            raise ValueError("unsupported database URL scheme %r: use %s" % (self.scheme, ", ".join(sorted(dialects))))
        self.dialect = dialects[self.scheme]()

    # -- connections ----------------------------------------------------------
    def _open(self):
        u, o = self._u, self.options
        user, pw = unquote(u.username or ""), unquote(u.password or "") or None
        dbname = unquote(u.path.lstrip("/"))
        qt = float(o.get("query_timeout", 10))  # seconds; 0 = no limit
        if self.scheme in ("postgresql", "postgres"):
            import psycopg
            ssl = o.get("sslmode", "prefer")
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
            import decimal
            import sqlite3
            # values outside a column's own conversion (price * Decimal("1.1")) reach the driver as they are, and
            # sqlite3 refuses Decimal. A number, as SQLite holds DECIMAL columns: text would compare as text
            sqlite3.register_adapter(decimal.Decimal, float)
            path = u.path[1:] if u.path.startswith("/") else u.path   # sqlite:///rel.db, sqlite:////abs.db
            # with max_connections an idle connection moves between threads; only one uses it at a time
            c = sqlite3.connect(path or ":memory:", timeout=float(o.get("timeout", 5)), isolation_level=None,
                                check_same_thread=not self._max)
            c.execute("PRAGMA foreign_keys = ON")
            c.execute("PRAGMA case_sensitive_like = ON")  # contains() matches case, as on PostgreSQL; icontains() does not
            if o.get("journal_mode", "wal") and path not in ("", ":memory:"):
                want = "wal" if o.get("journal_mode", "wal") == "wal" else "delete"
                end = time.monotonic() + float(o.get("timeout", 5))
                while c.execute("PRAGMA journal_mode").fetchone()[0].lower() != want:
                    try:  # changing it needs the file to itself: processes that start together take turns
                        c.execute("PRAGMA journal_mode = %s" % want.upper())
                    except sqlite3.OperationalError:
                        if time.monotonic() > end:
                            raise
                        time.sleep(0.05)
            return c
        if self.scheme in ("mysql", "mariadb"):
            try:
                import pymysql as mod
            except ImportError:
                import MySQLdb as mod  # mysqlclient
                if _mysql_ssl(o) is not None:
                    raise ImportError("TLS to MySQL (ssl=, sslca=) needs pymysql: pip install pymysql") from None
            # read_timeout: a connection a firewall dropped, or a query stuck on a lock, fails instead of
            # holding its thread forever
            # pymysql only: mysqlclient fixes them at connect, so migrations could not lift them (see _no_query_timeout)
            # and a long migration would be cut off by the client while the server finished it, unrecorded
            kw = {"read_timeout": max(1, round(qt)), "write_timeout": max(1, round(qt))} if qt and mod.__name__ == "pymysql" else {}
            ssl = _mysql_ssl(o)
            if ssl is not None:
                kw["ssl"] = ssl
            return mod.connect(host=u.hostname or "127.0.0.1", port=u.port or 3306, user=user, password=pw or "",
                               database=dbname, charset="utf8mb4", autocommit=False,
                               connect_timeout=int(o.get("connect_timeout", 5)), **kw)
        raise ValueError("unsupported database URL scheme %r" % self.scheme)

    def _before_fork(self):
        with self._cv:
            self._keep = [h.c for h in self._all if h.c is not None]

    def _after_fork(self):
        self._keep = None

    def _forget(self):
        # after fork, in the child: drop the inherited connections without closing them (closing, or freeing
        # one, sends a goodbye on the socket the parent still uses); the next query opens a fresh one. Every
        # thread's: the child has only this thread, so the others' thread-local connections would be freed
        self._inherited, self._keep = self._keep, None
        self._all = weakref.WeakSet()
        self._tl = threading.local()
        self._cv = threading.Condition()  # the parent's may have been held by a thread that does not exist here
        self._held = set()
        self._waiters = 0
        if self._auto_max:  # made before serve() knew the worker count: this worker's share
            self._max = _default_max()

    def pool_stats(self) -> dict[str, int]:
        """Per-process connection counts. No database round trip, including before first use."""
        with self._cv:
            holders = self._held if self._max else self._all
            return dict(limit=self._max, connections=sum(h.c is not None for h in holders),
                        busy=sum(bool(h.busy) for h in holders), waiters=self._waiters)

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
            with self._cv:
                self._all.add(h)
            tl.depth = 0
            tl.lost = False
        if tl.lost:  # (only ever set inside a transaction)
            raise Unavailable(_LOST)
        if not self._max:
            c = h.c
            if c is None or getattr(c, "broken", False) or not h.busy and self._stale(h):
                if tl.depth:  # a new connection would run the rest of the block outside any transaction
                    tl.lost = True
                    self.close()
                    raise Unavailable(_LOST)
                if c is not None:
                    with contextlib.suppress(Exception):
                        c.close()
                    h.c = None
                c = h.c = self._connect()
                tl.depth = 0
            h.busy += 1
            return c
        if tl.depth and (h.c is None or getattr(h.c, "broken", False)):  # closed or lost inside a transaction
            tl.lost = True
            self.close()
            raise Unavailable(_LOST)
        c = h.c
        if c is not None and not getattr(c, "broken", False):
            if h.busy:  # nested in a transaction or a pin: this thread holds it already
                h.busy += 1
                return c
            if _take(h) and not self._stale(h):  # still ours: no other thread took it over while it was idle
                h.busy = 1
                return c
        with self._cv:
            self._waiters += 1  # before looking: a _release() from now on sees it and wakes us
            try:
                h.free.clear()  # deciding for h here; others take connections over only under this lock
                if h.c is not None and getattr(h.c, "broken", False):
                    with contextlib.suppress(Exception):
                        h.c.close()
                    h.c = None
                    self._held.discard(h)
                end = time.monotonic() + self._wait
                while h.c is None:
                    if h in self._held:  # its place is still reserved (close() while in use): reconnect in it
                        break
                    if len(self._held) < self._max:
                        self._held.add(h)  # reserves the place; the connection is opened below, outside the lock
                        break
                    v = next((v for v in self._held if not v.thread.is_alive() or _take(v)), None)
                    if v is not None:  # an idle connection, or one whose thread ended: take it over
                        self._held.discard(v)
                        self._held.add(h)
                        c, v.c = v.c, None
                        if v.busy and c is not None:  # its thread died in mid-use: the session state is unknown
                            with contextlib.suppress(Exception):
                                c.close()
                            c = None
                        h.c, h.used = c, v.used
                        break
                    left = end - time.monotonic()
                    if left <= 0:
                        raise Unavailable("no free database connection after %g s (max_connections=%d)"
                                          % (self._wait, self._max))
                    self._cv.wait(left)
            finally:
                self._waiters -= 1
            h.busy += 1
        if h.c is not None and not (h.busy == 1 and self._stale(h)):  # (checked outside the lock: it may wait)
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

    def _stale(self, h):
        """True when h's connection sat idle for IDLE_PING seconds and no longer answers (the database restarted,
        a firewall or MySQL's wait_timeout dropped it): it is closed, for the caller to reconnect in its place.
        Without this the next request on every idle connection failed."""
        if time.monotonic() - h.used < IDLE_PING:
            return False
        c = h.c
        try:
            cur = c.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            cur.close()
            if not self._explicit_tx:
                c.rollback()  # end the implicit transaction the driver opened for it
            h.used = time.monotonic()
            return False
        except Exception:
            with contextlib.suppress(Exception):
                c.close()
            h.c = None
            return True

    def _release(self):
        h = self._tl.h
        h.busy -= 1
        if not h.busy:
            h.used = time.monotonic()
            # the connection goes back to the pool (or to this thread's next request): a transaction begun by hand
            # and left open would carry its uncommitted rows and its locks to whoever uses it next
            left_open = h.c is not None and self._in_tx(h.c)
            if left_open:
                with contextlib.suppress(Exception):
                    h.c.rollback()
            if self._max:
                h.free.append(True)  # before reading _waiters: a thread that starts waiting later sees the token
                if self._waiters:
                    with self._cv:
                        self._cv.notify()
            if left_open:
                if sys.exc_info()[1] is None:
                    raise DbError(_LEFT_OPEN)
                log.warning(_LEFT_OPEN)  # (an error is already on its way: don't replace it)

    @contextlib.contextmanager
    def _pin(self):
        """keep this thread on one connection for the block: session state (locks, PRAGMAs) lives on it"""
        self._conn()
        try:
            yield
        finally:
            self._release()

    @contextlib.contextmanager
    def _no_query_timeout(self):
        """run the block without query_timeout, on this thread's pinned connection. For migrations: building an
        index or rewriting a large table takes minutes, and on MySQL a statement the client gives up
        on still finishes on the server, so the change would be made but not recorded."""
        qt = float(self.options.get("query_timeout", 10))
        if not qt or self.scheme == "sqlite" or getattr(self._tl, "unlimited", False):  # (nested: the outer one restores)
            yield
            return
        self._tl.unlimited = True
        try:
            with self._unlimited(qt):
                yield
        finally:
            self._tl.unlimited = False

    @contextlib.contextmanager
    def _unlimited(self, qt):
        with self._pin():
            c = self._conn()
            self._release()  # (_pin holds it)
            _set_query_timeout(self.scheme, c, 0)
            try:
                yield
            finally:
                if getattr(self._tl.h, "c", None) is c:  # (a lost connection was replaced by a fresh, limited one)
                    with contextlib.suppress(Exception):
                        _set_query_timeout(self.scheme, c, qt)

    def close_idle(self) -> None:
        """Close idle pooled connections across threads. Active borrowers keep their connections."""
        idle = []
        with self._cv:
            for h in tuple(self._held):
                # Claim the same token as a borrower, including the owner's lock-free path.
                if _take(h):
                    self._held.remove(h)
                    if h.c is not None:
                        idle.append(h.c)
                        h.c = None
            self._cv.notify_all()
        for c in idle:
            with contextlib.suppress(Exception):
                c.close()

    def close(self) -> None:
        h = getattr(self._tl, "h", None)
        if h is not None and h.c is not None:
            with self._cv:
                with contextlib.suppress(Exception):
                    h.c.close()
                h.c = None
                if not h.busy:  # in use: the place stays reserved for the reconnect
                    h.free.clear()
                    self._held.discard(h)
                    self._cv.notify()

    # -- execution ------------------------------------------------------------
    @property
    def _explicit_tx(self):
        """Postgres and SQLite run in autocommit mode and get explicit BEGIN/COMMIT; DB-API drivers
        for MySQL keep an implicit transaction that we commit per statement."""
        return self.scheme in ("postgresql", "postgres", "sqlite")

    def _execute(self, sql, params=()):
        """run SQL with the database's own placeholders and a list of values -> Result"""
        c = self._conn()
        try:
            cur = c.cursor()
            try:
                if params:
                    if "%" in sql and self.scheme in ("mysql", "mariadb"):
                        sql = _mysql_percent(sql)
                    cur.execute(sql, list(params))
                else:  # no parameters: MySQL drivers would still run sql % () and choke on a literal %
                    cur.execute(sql)
                pr = getattr(cur, "pgresult", None)
                if pr is not None:  # psycopg: its description builds a Column object per column on every access
                    names = [pr.fname(i).decode() for i in range(pr.nfields)]
                else:
                    names = [d[0] for d in cur.description or ()]
                rows = [list(r) for r in cur.fetchall()] if names else []
                res = Result(names, rows, cur.rowcount, getattr(cur, "lastrowid", None))
            except Exception as e:
                self._raise(e, c)
            finally:
                with contextlib.suppress(Exception):
                    cur.close()
            if getattr(self._tl, "depth", 0) == 0 and not self._explicit_tx:
                try:
                    c.commit()  # outside a transaction every statement commits by itself
                except Exception as e:  # a connection lost here must be closed, or it fails every later statement
                    self._raise(e, c)
            return res
        finally:
            self._release()

    def _raise(self, e, c):
        """raise a driver error as ours: Unavailable for a lost connection, Conflict or DbError otherwise"""
        tl = self._tl
        if getattr(tl, "depth", 0) == 0 and not self._explicit_tx:
            with contextlib.suppress(Exception):
                c.rollback()
        lost = _is_disconnect(e) or getattr(c, "broken", False) or getattr(c, "closed", False) is True  # (psycopg's flags)
        if self.scheme != "sqlite" and lost:  # (SQLite has no connection to lose; its texts mislead)
            if getattr(tl, "depth", 0):
                tl.lost = True  # the rest of the block must fail, not run in autocommit on a new connection
            self.close()  # reconnect on next use
            raise Unavailable(str(e)) from None
        # psycopg appends DETAIL and CONTEXT lines to str(e): keep the server's one-line message
        raise _classify(getattr(getattr(e, "diag", None), "message_primary", None) or str(e), e) from None

    @contextlib.contextmanager
    def transaction(self):
        """with db.transaction(): ... commit on success, roll back on exception. Nests via savepoints."""
        c = self._conn()
        tl = self._tl
        try:
            depth = tl.depth
            explicit = self._explicit_tx
            if depth == 0:
                if explicit:  # SQLite: take the write lock now, so a read-then-write block waits instead of failing
                    self.execute_raw("BEGIN IMMEDIATE" if self.scheme == "sqlite" else "BEGIN")
            else:
                self.execute_raw(self.dialect.savepoint("sp%d" % depth))
            tl.depth = depth + 1
            try:
                yield self
            except BaseException:
                tl.depth = depth
                if tl.lost:  # the connection is gone, and with it the transaction
                    tl.lost = depth > 0
                    raise
                if depth == 0:
                    with contextlib.suppress(Exception):  # a dead connection has nothing to roll back
                        self.execute_raw("ROLLBACK") if explicit else c.rollback()
                else:
                    self.execute_raw(self.dialect.rollback_to("sp%d" % depth))
                raise
            tl.depth = depth
            if tl.lost:  # the block caught the error of the lost connection
                tl.lost = depth > 0
                raise Unavailable(_LOST)
            if depth == 0:
                try:
                    status = self.execute_raw("COMMIT") if explicit else c.commit()
                except Exception as e:
                    with contextlib.suppress(Exception):  # don't leave the connection inside the transaction
                        self.execute_raw("ROLLBACK") if explicit else c.rollback()
                    if isinstance(e, DbError):
                        raise
                    self._raise(e, c)
                if status == "ROLLBACK":  # PostgreSQL ends a transaction that had an error with ROLLBACK, silently
                    raise DbError("the transaction was rolled back: a statement in it failed, and the error was "
                                  "caught inside the block (wrap that statement in its own db.transaction())")
            else:
                rel = self.dialect.release("sp%d" % depth)
                if rel:
                    self.execute_raw(rel)
        finally:
            self._release()

    def bind(self, *models: "type[Model]") -> None:
        """make these models (and their many-to-many link tables) use this database: db.bind(Author, Book).
        A model uses one database at a time: binding it again moves it. Bind at startup, before requests."""
        for m in models:
            if not (isinstance(m, type) and issubclass(m, Model)):
                raise TypeError("bind() takes model classes: db.bind(Author, Book), not %r" % (m,))
        for m in _with_links(models):
            m._meta.db = self
        self.models += [m for m in models if m not in self.models]

    def sql(self, text: "str | dict[str, str]", **params: typing.Any) -> "SQL":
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
        db.transaction(), committing is yours on MySQL."""
        c = self._conn()
        try:
            yield c
        finally:
            self._release()

    def table(self, name: str) -> "Query[dict[str, typing.Any]]":
        """a query on a table by name, for what no model covers: db.table("books b").where(...).all() gives
        dicts. The same Query as Book.where(...): where, order, limit, select, group, having, join; update,
        delete, insert and upsert write."""
        _ref(self.dialect, name, True)
        return Query(None, self, name)

    def execute_raw(self, sql):
        """run one statement without parameters (BEGIN, COMMIT, PRAGMA) -> the driver's status text, if it has one"""
        c = self._conn()
        try:
            cur = c.cursor()
            try:
                cur.execute(sql)
                return getattr(cur, "statusmessage", None)
            except Exception as e:
                self._raise(e, c)
            finally:
                with contextlib.suppress(Exception):
                    cur.close()
        finally:
            self._release()


_LOST = "the database connection was lost inside this transaction: nothing in it was saved"
_LEFT_OPEN = ("a transaction was left open outside db.transaction() (BEGIN run by hand, or a write not committed on "
              "db.connection()): it was rolled back so it cannot reach another request. Use: with db.transaction(): ...")


def _pg_in_tx(c):
    return c.pgconn.transaction_status in (2, 3)  # INTRANS, INERROR


def _sqlite_in_tx(c):
    return c.in_transaction


def _mysql_in_tx(c):
    # pymysql: the server's SERVER_STATUS_IN_TRANS flag, set by a write until it is committed. mysqlclient has no
    # such attribute: no check there
    return getattr(c, "server_status", 0) & 1


def _dicts(res):
    if len(set(res.columns)) != len(res.columns):
        raise ValueError("two result columns are named alike: give them aliases (AS ...)")
    return [dict(zip(res.columns, r)) for r in res.rows]


def _set_query_timeout(scheme, c, qt):
    """change query_timeout (seconds, 0 = none) on an open connection, as _open() set it"""
    if scheme in ("postgresql", "postgres"):
        c.execute("SET statement_timeout = %d" % (qt * 1000))
    elif scheme in ("mysql", "mariadb"):  # pymysql reads these before each socket read and write
        c._read_timeout = c._write_timeout = max(1, round(qt)) if qt else None


def _is_disconnect(e):
    if isinstance(e, (OSError, ConnectionError)):
        return True
    if type(e).__name__ not in ("OperationalError", "InterfaceError"):
        return False
    code = e.args[0] if e.args else None
    if isinstance(code, int):  # MySQL drivers give the error number: the text may quote the app's own data ('closed')
        # ER_SERVER_SHUTDOWN (1053) also invalidates the session. Discard it before the next checkout.
        return code in (0, 1053, 2006, 2013, 2055)
    return any(w in str(e).lower() for w in ("lost connection", "gone away", "closed", "broken pipe", "not connected",
                                             "end-of-file"))


_MY_QUOTED = re.compile(r"""('(?:[^'\\]|\\.|'')*'|"(?:[^"\\]|\\.|"")*"|`(?:[^`]|``)*`)""", re.S)


@functools.lru_cache(maxsize=1024)
def _mysql_percent(sql):
    """MySQL drivers run sql % params: a literal % (LIKE 'a%', a % 2) must be %%; the %s placeholders stay"""
    parts = _MY_QUOTED.split(sql)
    return "".join(p.replace("%", "%%") if i % 2 else re.sub(r"%(?!s)", "%%", p) for i, p in enumerate(parts))


def _mysql_ssl(o):
    """MySQL TLS from the URL -> an SSLContext for pymysql, or None for no TLS.
    ssl=1: encrypt and check the server's certificate and name against the system CAs; sslca=/path/ca.pem:
    against that CA; ssl=insecure: encrypt without checking (a self-signed server you reach privately)"""
    import ssl
    mode, ca = o.get("ssl", ""), o.get("sslca")
    if mode in ("", "0", "false", "no", "off") and not ca:
        return None
    ctx = ssl.create_default_context(cafile=ca)
    if mode == "insecure":
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx


def _classify(msg, orig=None):
    if orig is not None:  # every DB-API driver raises IntegrityError (or a subclass) for constraint violations
        return Conflict(msg) if any(k.__name__ == "IntegrityError" for k in type(orig).__mro__) else DbError(msg)
    m = msg.lower()
    if any(w in m for w in ("unique", "duplicate", "foreign key", "violates", "not null", "not-null", "constraint")):
        return Conflict(msg)
    return DbError(msg)


_QUOTED = re.compile(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")""")
_NAMED = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")  # :name, but not a PostgreSQL ::cast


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


# what Database hands out is defined in modules that need Database themselves: they load here, last.
# model comes first: it pulls in expr and query once its own classes exist.
from .model import Model, _with_links  # noqa: E402, I001
from .expr import SQL, _ref  # noqa: E402
from .query import Query  # noqa: E402
