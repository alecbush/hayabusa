"""models: fields (declared by annotation), relations, the Model class"""
import copy
import datetime as _dt
import decimal as _decimal
import inspect
import json as _json
import re
import sys
import types
import typing
import uuid as _uuid

from .dialects import _UTC
from .errors import MultipleFound, NotFound, NotLoaded, ValidationError
from .pool import _db

_NOTSET = object()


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
    kind = property(lambda self: "bigint" if self.big else "int")  # AlterColumn(big=True) widened nothing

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
        if d.adjusted() >= self.max_digits - self.places:  # (quantize would raise InvalidOperation on 1e30)
            raise ValueError("more than %d digits" % self.max_digits)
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
        return pk.kind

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
        if obj.pk is None:  # its links would compare with NULL: every unlinked row
            raise ValueError("save the %s before using its %s" % (type(obj).__name__, m.name if self.forward else m.reverse_name))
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
        if obj.pk is None:  # "author_id IS NULL" would be every row without an author
            raise ValueError("save the %s before using its %s" % (type(obj).__name__, self.f.related_name or "related rows"))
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


def col(**options: typing.Any) -> typing.Any:
    """options of a column whose type is its annotation: title: str = col(max_length=200, index=True).
    For every type: default (a value or a function), unique, index, primary_key, column (its name in the table).
    str: max_length. Decimal: digits, places. int: big. datetime: tz, auto_now, auto_now_add."""
    return _Spec("col", options)


def ref(backref: typing.Optional[str] = None, on_delete: str = "cascade", **options: typing.Any) -> typing.Any:
    """options of a reference to another model: author: Author = ref(backref="books", on_delete="cascade").
    backref names the way back (author.books); on_delete is "cascade", "set null", "restrict" or "no action";
    also default, unique, index."""
    return _Spec("ref", dict(options, related_name=backref, on_delete=on_delete.upper()))


def many(backref: typing.Optional[str] = None, table: typing.Optional[str] = None) -> typing.Any:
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
            a = eval(a, dict(vars(sys.modules.get(cls.__module__, typing))), dict(vars(cls)))  # no module: exec'd code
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


_M = typing.TypeVar("_M", bound="Model")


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

    if typing.TYPE_CHECKING:  # the query methods of the class, as a type checker should see them
        id: typing.Any
        NotFound: typing.ClassVar[type[NotFound]]
        MultipleFound: typing.ClassVar[type[MultipleFound]]

        @classmethod
        def where(cls: type[_M], *conds: typing.Any, **equal: typing.Any) -> "Query[_M]": ...
        @classmethod
        def using(cls: type[_M], db: typing.Any) -> "Query[_M]": ...
        @classmethod
        def get(cls: type[_M], *conds: typing.Any, **equal: typing.Any) -> _M: ...
        @classmethod
        def all(cls: type[_M]) -> list[_M]: ...
        @classmethod
        def create(cls: type[_M], **values: typing.Any) -> _M: ...
        @classmethod
        def insert(cls: type[_M], *rows: typing.Any) -> list[_M]: ...
        @classmethod
        def upsert(cls: type[_M], values: dict[str, typing.Any], /, *, conflict: typing.Sequence[typing.Any],
                   update: typing.Sequence[typing.Any] | None = None) -> _M: ...

    def __init__(self, **kw: typing.Any) -> None:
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
            if f.primary_key and d.get("_saved") and value != d.get(f.attr):  # save() would write another row
                raise AttributeError("the primary key of a saved %s cannot change" % type(self).__name__)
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

    def to_dict(self) -> dict[str, typing.Any]:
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

    def save(self: _M, db: typing.Any = None) -> _M:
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

    def delete(self, db: typing.Any = None) -> None:
        if self.pk is None:
            raise ValueError("cannot delete an unsaved %s" % type(self).__name__)
        Query(self._meta.model, _db(db or self._db, type(self))).where(self._meta.pk.col == self.pk).delete()
        self.__dict__["_saved"] = False

    def refresh(self: _M) -> _M:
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


def _with_links(models):
    """models plus the link tables of their many-to-many fields"""
    out = list(models)
    for m in models:
        for mm in m._meta.m2m.values():
            if mm.through not in out:
                out.append(mm.through)
    return out


# columns and queries are built on models, and models hand them out: they load here, last
from .expr import _RESERVED, Cmp, Col  # noqa: E402
from .query import M2MQuery, Query  # noqa: E402
