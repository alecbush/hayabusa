"""Minimal sync Postgres client (extended protocol, prepared-statement cache) + tiny ORM.

Auth: trust, password, md5, SCRAM-SHA-256 (server signature verified).
TLS: sslmode="disable" | "require" (encrypt, no cert check) | "verify-full" (encrypt + verify cert and host).
A connection that hits a socket error is discarded; the next conn() call reconnects. Queries are never retried.
"""
import base64
import contextlib
import hashlib
import hmac
import os
import re
import socket
import ssl
import struct
import sys
import threading
import time

_u = struct.unpack_from
def _safe(fn):
    def conv(b):
        try:
            return fn(b.decode())
        except ValueError:  # e.g. 'infinity' timestamps: keep the text
            return b.decode()
    return conv


def _bytea(b):
    return bytes.fromhex(b[2:].decode()) if b[:2] == b"\\x" else b


import datetime as _dt
import decimal as _decimal
import json as _json
import uuid as _uuid

if sys.version_info >= (3, 11):
    _time, _datetime = _dt.time.fromisoformat, _dt.datetime.fromisoformat
else:  # before 3.11, fromisoformat wants 3 or 6 fraction digits and a +HH:MM offset; PostgreSQL sends '.5' and '+00'
    _ISO = re.compile(r"\.(\d+)|([+-]\d\d)$")

    def _iso(s):
        return _ISO.sub(lambda m: "." + m.group(1).ljust(6, "0")[:6] if m.group(1) else m.group(2) + ":00", s)

    def _time(s):
        return _dt.time.fromisoformat(_iso(s))

    def _datetime(s):
        return _dt.datetime.fromisoformat(_iso(s))

_CONV = {20: int, 21: int, 23: int, 26: int, 700: float, 701: float, 16: lambda b: b == b"t",
         17: _bytea, 114: _json.loads, 3802: _json.loads, 1700: _safe(_decimal.Decimal),
         1082: _safe(_dt.date.fromisoformat), 1083: _safe(_time),
         1114: _safe(_datetime), 1184: _safe(_datetime),
         2950: _safe(_uuid.UUID)}


class PGError(Exception):
    pass


def _frame(t, body):
    return t + struct.pack("!i", len(body) + 4) + body


def _decode(b):
    return b.decode()


def _errmsg(b):
    f = {x[:1]: x[1:] for x in b.split(b"\0") if x}
    return f.get(b"M", b"unknown error").decode("utf-8", "replace")


class PG:
    def __init__(self, host="127.0.0.1", port=5432, user="postgres", database="postgres",
                 password=None, sslmode="disable", timeout=5.0, query_timeout=10.0, timezone="UTC"):
        """timeout: connect + auth limit. query_timeout: max wait for any reply; a hung database
        (frozen, partitioned) then fails the request instead of blocking its worker forever."""
        self.broken = False
        if host.startswith("/"):  # unix socket dir, as libpq does: cheaper than loopback TCP on the same host
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(timeout)
            s.connect("%s/.s.PGSQL.%d" % (host, port))
        else:
            s = socket.create_connection((host, port), timeout)
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if sslmode != "disable":
                s.sendall(struct.pack("!ii", 8, 80877103))  # SSLRequest
                if s.recv(1) != b"S":
                    s.close()
                    raise PGError("server does not support TLS (sslmode=%s)" % sslmode)
                ctx = ssl.create_default_context()
                if sslmode == "require":
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                elif sslmode != "verify-full":
                    raise ValueError("sslmode must be disable, require or verify-full")
                s = ctx.wrap_socket(s, server_hostname=host)
        s.settimeout(timeout)  # auth must finish within `timeout` too
        self.s = s
        self.query_timeout = query_timeout
        self.buf = b""
        self.stmts = {}  # sql -> (name, column names, converters)
        self._seq = 0
        self.last_tag = b""
        p = b"user\0%s\0database\0%s\0TimeZone\0%s\0\0" % (user.encode(), database.encode(), timezone.encode())
        s.sendall(struct.pack("!ii", len(p) + 8, 196608) + p)
        while True:
            t, b = self._msg()
            if t == b"R":
                code = _u("!i", b)[0]
                if code == 0:
                    continue
                if password is None:
                    raise PGError("server requires a password")
                if code == 3:
                    self.s.sendall(_frame(b"p", password.encode() + b"\0"))
                elif code == 5:
                    inner = hashlib.md5(password.encode() + user.encode()).hexdigest().encode()
                    self.s.sendall(_frame(b"p", b"md5" + hashlib.md5(inner + b[4:8]).hexdigest().encode() + b"\0"))
                elif code == 10:
                    self._scram(password, b[4:])
                else:
                    raise PGError("unsupported auth method %d" % code)
            elif t == b"E":
                raise PGError(_errmsg(b))
            elif t == b"Z":
                break
        s.settimeout(query_timeout)

    def _scram(self, password, mechs):
        if b"SCRAM-SHA-256\0" not in mechs:
            raise PGError("server offers no SCRAM-SHA-256")
        nonce = base64.b64encode(os.urandom(18))
        first_bare = b"n=,r=" + nonce
        first = b"n,," + first_bare
        self.s.sendall(_frame(b"p", b"SCRAM-SHA-256\0" + struct.pack("!i", len(first)) + first))
        t, b = self._msg()
        if t != b"R" or _u("!i", b)[0] != 11:
            raise PGError(_errmsg(b) if t == b"E" else "unexpected SCRAM reply")
        server_first = b[4:]
        a = dict(x.split(b"=", 1) for x in server_first.split(b","))
        if not a[b"r"].startswith(nonce):
            raise PGError("SCRAM nonce mismatch")
        salted = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(a[b"s"]), int(a[b"i"]))
        client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
        without_proof = b"c=biws,r=" + a[b"r"]
        auth_msg = first_bare + b"," + server_first + b"," + without_proof
        sig = hmac.new(hashlib.sha256(client_key).digest(), auth_msg, hashlib.sha256).digest()
        proof = bytes(x ^ y for x, y in zip(client_key, sig))
        self.s.sendall(_frame(b"p", without_proof + b",p=" + base64.b64encode(proof)))
        t, b = self._msg()
        if t == b"E":
            raise PGError(_errmsg(b))
        if t != b"R" or _u("!i", b)[0] != 12:
            raise PGError("unexpected SCRAM final reply")
        server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
        expect = b"v=" + base64.b64encode(hmac.new(server_key, auth_msg, hashlib.sha256).digest())
        if not hmac.compare_digest(b[4:], expect):  # proves the server knows the password: blocks impostors
            raise PGError("SCRAM server signature mismatch")

    @property
    def rowcount(self):
        """rows affected by the last INSERT/UPDATE/DELETE (from the server's command tag)"""
        tail = self.last_tag.rsplit(b" ", 1)[-1]
        return int(tail) if tail.isdigit() else -1

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass

    def _msg(self):
        buf = self.buf
        while len(buf) < 5 or len(buf) < 1 + _u("!i", buf, 1)[0]:
            d = self.s.recv(65536)
            if not d:
                raise ConnectionError("postgres closed the connection")
            buf += d
        n = _u("!i", buf, 1)[0]
        self.buf = buf[1 + n:]
        return buf[:1], buf[5:1 + n]

    def _run(self, data):
        """send, then walk the reply by offset (no re-slicing the buffer per message)"""
        try:
            return self._run_io(data)
        except OSError:
            self.broken = True
            raise

    def _run_io(self, data):
        self.s.sendall(data)
        recv = self.s.recv
        buf, p = self.buf, 0
        rows, desc, err = [], None, None
        while True:
            if len(buf) - p < 5 or len(buf) - p < 1 + _u("!i", buf, p + 1)[0]:
                d = recv(262144)
                if not d:
                    raise ConnectionError("postgres closed the connection")
                buf = buf[p:] + d if p else buf + d
                p = 0
                continue
            t = buf[p]
            e = p + 1 + _u("!i", buf, p + 1)[0]
            if t == 68:  # D
                rows.append(buf[p + 5:e])
            elif t == 84:  # T
                desc = buf[p + 5:e]
            elif t == 69:  # E
                err = buf[p + 5:e]
            elif t == 67:  # C: command tag, e.g. b"UPDATE 3"
                self.last_tag = buf[p + 5:e - 1]
            elif t == 90:  # Z
                self.buf = buf[e:]
                break
            p = e
        if err:
            raise PGError(_errmsg(err))
        return rows, desc

    def _prepare(self, sql):
        if len(self.stmts) >= 1000:  # dynamic SQL must not leak server-side prepared statements
            self._run(b"".join(_frame(b"C", b"S" + n) for n, _, _ in self.stmts.values()) + _frame(b"S", b""))
            self.stmts.clear()
        name = b"s%d\0" % self._seq
        self._seq += 1
        _, desc = self._run(_frame(b"P", name + sql.encode() + b"\0\0\0")
                            + _frame(b"D", b"S" + name) + _frame(b"S", b""))
        names, conv = [], []
        if desc:
            p = 2
            for _ in range(_u("!h", desc)[0]):
                e = desc.index(b"\0", p)
                names.append(desc[p:e].decode())
                conv.append(_CONV.get(_u("!i", desc, e + 7)[0], _decode))
                p = e + 19
        st = self.stmts[sql] = (name, names, conv)
        return st

    def query(self, sql, params=()):
        """-> (column names, list of row lists). Params are sent as text, never spliced into SQL."""
        st = self.stmts.get(sql) or self._prepare(sql)
        name, names, conv = st
        parts = [b"\0", name, b"\0\0", struct.pack("!h", len(params))]
        for v in params:
            if v is None:
                parts.append(b"\xff\xff\xff\xff")
            else:
                t = type(v)
                if t is bool:
                    v = b"t" if v else b"f"
                elif t is bytes:
                    v = b"\\x" + v.hex().encode()
                elif t is dict or t is list:
                    v = _json.dumps(v, separators=(",", ":"), default=str).encode()
                elif t is _dt.datetime or t is _dt.date or t is _dt.time:
                    v = v.isoformat().encode()
                else:
                    v = str(v).encode()
                parts.append(struct.pack("!i", len(v)) + v)
        parts.append(b"\0\0")
        rows, _ = self._run(_frame(b"B", b"".join(parts)) + _frame(b"E", b"\0\0\0\0\0") + _frame(b"S", b""))
        out = []
        for b in rows:
            p, row = 2, []
            for c in conv:
                n = _u("!i", b, p)[0]
                p += 4
                if n < 0:
                    row.append(None)
                else:
                    row.append(c(b[p:p + n]))
                    p += n
            out.append(row)
        return names, out


_cfg = {}
_tl = threading.local()
_down_until = [0.0]  # after a failed connect, fail fast for a moment instead of every request waiting
FAIL_FAST_SECONDS = 2.0


def configure(**kw):
    _cfg.update(kw)


def _forget():
    # after fork, in the child: drop the inherited connection without closing it (closing would send a
    # goodbye on the socket the parent still uses); conn() then opens a fresh one
    global _tl
    _inherited.append(getattr(_tl, "c", None))
    _tl = threading.local()


_inherited = []
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_forget)


def conn():
    """one connection per thread and per process (a forked worker never reuses its parent's socket)"""
    c = getattr(_tl, "c", None)
    if c is None or c.broken:
        if c is not None:
            c.close()
        _tl.c = None
        if time.monotonic() < _down_until[0]:
            raise PGError("database unavailable (recent connect failure)")
        try:
            c = _tl.c = PG(**_cfg)
        except (OSError, PGError):
            _down_until[0] = time.monotonic() + FAIL_FAST_SECONDS
            raise
    return c


@contextlib.contextmanager
def transaction():
    """with transaction(): ...  -> commit on success, rollback on any exception"""
    c = conn()
    c.query("begin")
    try:
        yield c
    except BaseException:
        if not c.broken:
            c.query("rollback")
        raise
    c.query("commit")


# ---- ORM -------------------------------------------------------------------
class Field:
    pass


def Int():
    return Field()


def Text():
    return Field()


class Model:
    """class Item(Model): name = Text(); price = Int()  -> table `items` with serial `id`."""

    def __init_subclass__(cls):
        cls._cols = ["id"] + [k for k, v in vars(cls).items() if isinstance(v, Field)]
        cls._table = cls.__dict__.get("table") or cls.__name__.lower() + "s"
        cls._sel = "select %s from %s" % (", ".join(cls._cols), cls._table)

    @classmethod
    def _load(cls, sql, params=()):
        out = []
        for r in conn().query(sql, params)[1]:
            o = object.__new__(cls)
            o.__dict__ = dict(zip(cls._cols, r))
            out.append(o)
        return out

    @classmethod
    def get(cls, id):
        r = cls._load(cls._sel + " where id = $1", (id,))
        return r[0] if r else None

    @classmethod
    def all(cls, limit=100):
        return cls._load(cls._sel + " order by id limit $1", (limit,))

    @classmethod
    def filter(cls, limit=100, **kw):
        bad = [k for k in kw if k not in cls._cols]  # column names are spliced into SQL, so whitelist them
        if bad or not kw:
            raise ValueError("bad filter columns: %r" % (bad,))
        w = " and ".join("%s = $%d" % (k, i) for i, k in enumerate(kw, 1))
        return cls._load("%s where %s order by id limit $%d" % (cls._sel, w, len(kw) + 1), tuple(kw.values()) + (int(limit),))

    @classmethod
    def create(cls, **kw):
        if not kw or any(k not in cls._cols[1:] for k in kw):
            raise ValueError("bad create columns")
        sql = "insert into %s (%s) values (%s) returning %s" % (
            cls._table, ", ".join(kw), ", ".join("$%d" % i for i in range(1, len(kw) + 1)), ", ".join(cls._cols))
        return cls._load(sql, tuple(kw.values()))[0]

    def save(self):
        ks = self._cols[1:]
        sql = "update %s set %s where id = $%d" % (
            self._table, ", ".join("%s = $%d" % (k, i) for i, k in enumerate(ks, 1)), len(ks) + 1)
        conn().query(sql, [self.__dict__[k] for k in ks] + [self.id])

    def as_dict(self):
        return self.__dict__
