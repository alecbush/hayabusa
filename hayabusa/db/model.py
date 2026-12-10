"""model: models, relations, and lookups (Book.objects.filter(...))"""
import datetime as _dt
import decimal as _decimal
import logging
import re
import uuid as _uuid

from .columns import _UTC, AutoField, DateTime, Field, ForeignKey
from .engine import IntegrityError, MultipleObjectsReturned

_log = logging.getLogger("hayabusa")


class DoesNotExist(Exception):
    pass


class ValidationError(ValueError):
    def __init__(self, errors):
        super().__init__("; ".join("%s: %s" % kv for kv in errors.items()))
        self.errors = errors


def _db(db, model=None):
    """the database to use: the one given, else the one the model is bound to"""
    db = db or (model._meta.db if model is not None else None)
    if db is None:
        if model is None:
            raise RuntimeError("no database given")
        raise RuntimeError("%s is not bound to a database: call db.bind([%s])" % (model.__name__, model.__name__))
    return db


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
            self._through._meta.db = o._meta.db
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
            cache[name] = None if fk is None else self.f.target.objects.using(obj._db).get(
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
        qs = self.f.model.objects.using(obj._db).filter(**{self.f.attr: obj.pk})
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
        if cls.__dict__.get("_abstract"):  # db.Model: a base class, not a table
            return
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
        database = getattr(cls, "_database", None)  # set on db.Model: subclasses bind to that database
        if database is not None:
            meta.db = database
            database.models.append(cls)

    class _ObjectsDescriptor:
        def __get__(self, obj, owner):
            if obj is not None:
                raise AttributeError("objects is accessed on the class: %s.objects" % owner.__name__)
            return QuerySet(owner)

    objects = _ObjectsDescriptor()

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
        """Author.objects.annotate(n=Count("books")).filter(n__gt=1).order_by("-n")
        Book.objects.values("author__name").annotate(total=Sum("price"))   -> GROUP BY author name"""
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
                found = {t.pk: t for t in f.target.objects.using(self._dbobj).filter(
                    **{f.target._meta.pk.name + "__in": ids})} if ids else {}
                for o in objs:
                    o.__dict__.setdefault("_cache", {})[f.name] = found.get(o.__dict__.get(f.attr))
            elif name in meta.reverse:  # reverse: one query for all children
                rf = meta.reverse[name]
                groups = {o.pk: [] for o in objs}
                for child in rf.model.objects.using(self._dbobj).filter(**{rf.attr + "__in": list(groups)}).order_by(
                        rf.model._meta.pk.name):
                    groups[child.__dict__[rf.attr]].append(child)
                for o in objs:
                    o.__dict__.setdefault("_prefetch", {})[name] = groups[o.pk]
            elif name in meta.m2m or name in meta.m2m_reverse:  # one query through the link table
                m = meta.m2m.get(name) or meta.m2m_reverse[name]
                th = m.through
                near, far = (m.src, m.dst) if name in meta.m2m else (m.dst, m.src)
                groups = {o.pk: [] for o in objs}
                links = th.objects.using(self._dbobj).filter(**{near.attr + "__in": list(groups)}).select_related(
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

    def raw(self, sql, params=()):
        """run your own SELECT and get model instances back (columns matched by name)"""
        db = self.db
        res = db._execute(sql, params)
        meta = self.model._meta
        by_col = {f.column.lower(): f for f in meta.fields}
        fields = [by_col[c.lower()] for c in res.columns]
        return [_hydrate(self.model, db, [f.attr for f in fields], r, [f.to_python for f in fields]) for r in res.rows]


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
            have = set(th.objects.using(self._dbobj).filter(**{near.attr: obj.pk, far.attr + "__in": ids})
                       .values_list(far.attr, flat=True))
            new = [th(**{near.attr: obj.pk, far.attr: i}) for i in ids if i not in have]
            if new:
                _insert(self.db, th._meta, new)
        obj.__dict__.get("_prefetch", {}).clear()

    def remove(self, *objs):
        th, near, far, obj = self._ends()
        ids = self._ids(objs)
        if ids:
            th.objects.using(self._dbobj).filter(**{near.attr: obj.pk, far.attr + "__in": ids}).delete()
        obj.__dict__.get("_prefetch", {}).clear()

    def clear(self):
        th, near, far, obj = self._ends()
        th.objects.using(self._dbobj).filter(**{near.attr: obj.pk}).delete()
        obj.__dict__.get("_prefetch", {}).clear()

    def set(self, objs):
        th, near, far, obj = self._ends()
        want = list(dict.fromkeys(self._ids(objs)))
        with self.db.transaction():
            have = set(th.objects.using(self._dbobj).filter(**{near.attr: obj.pk}).values_list(far.attr, flat=True))
            gone = [i for i in have if i not in set(want)]
            if gone:
                th.objects.using(self._dbobj).filter(**{near.attr: obj.pk, far.attr + "__in": gone}).delete()
            new = [th(**{near.attr: obj.pk, far.attr: i}) for i in want if i not in have]
            if new:
                _insert(self.db, th._meta, new)
        obj.__dict__.get("_prefetch", {}).clear()

    def create(self, **kw):
        with self.db.transaction():
            o = self.model(**kw).save(self._dbobj)
            self.add(o)
        return o


def _with_links(models):
    """models plus the link tables of their many-to-many fields"""
    out = list(models)
    for m in models:
        for mm in m._meta.m2m.values():
            if mm.through not in out:
                out.append(mm.through)
    return out
