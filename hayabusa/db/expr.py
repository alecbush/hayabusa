"""expressions: columns, conditions and functions as objects, native SQL, and the compiler that turns them into
SQL with bound parameters"""
import datetime as _dt
import decimal as _decimal
import re
import uuid as _uuid

from .errors import MultipleFound, NotFound
from .model import ForeignKey, Model, _hydrate
from .pool import _dicts, _parse_named, _parsed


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
        """Book.id.in_([1, 2, 3]); an empty list matches nothing. A query that selects one column is a subquery."""
        return In(self, values if hasattr(values, "_compile") else list(values))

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
        left, f = c.side(self.lhs)
        if self.rhs is None:
            if self.op not in ("=", "<>"):
                raise ValueError("None compares with == and != only")
            return "%s IS %sNULL" % (left, "" if self.op == "=" else "NOT ")
        return "%s %s %s" % (left, self.op, c.value(self.rhs, f))

    def _key(self, leaves):
        if type(self.lhs) is Col and type(self.rhs) in _PLAIN:
            leaves.append(self)
            return self.op, self.lhs._model, self.lhs._parts  # the model too: Other.title must still be refused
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
        left, f = c.side(self.lhs)
        if hasattr(self.values, "_compile"):
            sub = self.values._comp()
            sub.params = c.params  # one list: the subquery's placeholders number on from the outer query's
            return "%s IN (%s)" % (left, self.values._compile(sub)[0])
        values = [v for v in self.values if v is not None]
        if not values:
            return "%s IS NULL" % left if len(values) < len(self.values) else c.dia.empty_false()
        sql = "%s IN (%s)" % (left, ", ".join(c.value(v, f) for v in values))
        # "x IN (1, NULL)" is never false, only unknown, so its NOT would match no row at all
        return "(%s OR %s IS NULL)" % (sql, left) if len(values) < len(self.values) else sql


class Between(Node):
    __slots__ = ("lhs", "low", "high")

    def __init__(self, lhs, low, high):
        self.lhs, self.low, self.high = lhs, low, high

    def _sql(self, c):
        left, f = c.side(self.lhs)
        return "%s BETWEEN %s AND %s" % (left, c.value(self.low, f), c.value(self.high, f))


def _like_escape(s, dia):
    s = s.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return s.replace("[", "![") if dia.name == "mssql" else s  # [a-z] is a wildcard in SQL Server's LIKE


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
        return c.dia.like(left, c.p(self.pattern % _like_escape(self.text, c.dia)), self.insensitive)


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
            return _avg_decimal
        return float
    if x.name == "sum" and f.kind == "bool":  # how many rows are true, not bool() of that number
        return _int_or_none
    return f.to_python


def _avg_decimal(v):
    d = _decimal.Decimal(str(v)).quantize(_decimal.Decimal("1e-10")).normalize()
    return d.quantize(1) if d == d.to_integral_value() else d  # normalize() writes 100 as 1E+2


def _int_or_none(v):
    return None if v is None else int(v)


def _count(v):
    return int(v or 0)


# names a field or relation cannot take: they would hide a method of the model, or of its columns (Book.author.<name>)
_RESERVED = frozenset(n for n in dir(Model) + dir(Col) if n[:1] != "_")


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

    def as_(self, model: type) -> "SQL":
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


def sql(text: "str | dict[str, str]", **params) -> SQL:
    """a piece of SQL for use inside a query: Book.where(sql("lower(:c) = :t", c=Book.title, t="go")),
    select(Book.title, n=sql("row_number() OVER (ORDER BY price)")), order(sql("random()"))"""
    return SQL(text, params)


def ident(name: str) -> Ident:
    """a checked, quoted name: db.sql("SELECT * FROM :t ORDER BY :c", t=ident(table), c=ident(column))"""
    return Ident(name)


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
        self.names = {}     # in a table query: column name -> the field of a bound model, where one describes it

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

    def side(self, x):
        """the left side of a comparison -> (its SQL, the field whose type the other side takes, or None)"""
        if type(x) is Col:
            return self.resolve(x)
        return self.sql(x), self.names.get(x.name.rpartition(".")[2]) if type(x) is Ident else None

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
