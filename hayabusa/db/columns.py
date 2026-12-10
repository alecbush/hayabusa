"""columns: the column types of models"""
import datetime as _dt
import decimal as _decimal
import json as _json
import uuid as _uuid
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, overload

_T = TypeVar("_T")
_F = TypeVar("_F", bound="Field[Any]")
_M = TypeVar("_M")
_NOTSET = object()
_UTC = _dt.timezone.utc


class Field(Generic[_T]):
    """a column. On the model class it stands for the column (Book.title); on an instance it is the value
    (book.title -> str). Text(null=True) types as str | None."""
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

    @overload
    def __get__(self: _F, obj: None, owner: Any) -> _F: ...
    @overload
    def __get__(self, obj: object, owner: Any) -> _T: ...

    def __get__(self, obj, owner):  # only reached when the instance has no value: its __dict__ comes first
        return self if obj is None else obj.__dict__.get(self.attr)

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


class AutoField(Field[int]):
    kind = "int"

    def __init__(self, big=False, **kw):
        super().__init__(primary_key=True, **kw)
        self.big = big

    def to_python(self, v):
        return v if v is None or type(v) is int else int(v)


class Int(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Int[int]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Int[int | None]", *, null: Literal[True], **kw: Any) -> None: ...

    kind = "int"

    def to_python(self, v):
        return v if v is None or type(v) is int else int(v)

    def clean(self, v):
        if type(v) is bool or not isinstance(v, int):
            raise ValueError("must be an integer")
        return v


class BigInt(Int[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "BigInt[int]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "BigInt[int | None]", *, null: Literal[True], **kw: Any) -> None: ...

    kind = "bigint"


class Float(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Float[float]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Float[float | None]", *, null: Literal[True], **kw: Any) -> None: ...

    kind = "float"

    def to_python(self, v):
        return v if v is None or type(v) is float else float(v)

    def clean(self, v):
        if type(v) is bool or not isinstance(v, (int, float, _decimal.Decimal)):
            raise ValueError("must be a number")
        return float(v)


class Decimal(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Decimal[_decimal.Decimal]", max_digits: int = 12, places: int = 2, *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Decimal[_decimal.Decimal | None]", max_digits: int = 12, places: int = 2, *, null: Literal[True], **kw: Any) -> None: ...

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


class Text(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Text[str]", max_length: int | None = None, *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Text[str | None]", max_length: int | None = None, *, null: Literal[True], **kw: Any) -> None: ...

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


class Bool(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Bool[bool]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Bool[bool | None]", *, null: Literal[True], **kw: Any) -> None: ...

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


class DateTime(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "DateTime[_dt.datetime]", tz: bool = True, auto_now: bool = False, auto_now_add: bool = False, *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "DateTime[_dt.datetime | None]", tz: bool = True, auto_now: bool = False, auto_now_add: bool = False, *, null: Literal[True], **kw: Any) -> None: ...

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


class Date(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Date[_dt.date]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Date[_dt.date | None]", *, null: Literal[True], **kw: Any) -> None: ...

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


class Time(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Time[_dt.time]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Time[_dt.time | None]", *, null: Literal[True], **kw: Any) -> None: ...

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


class JSON(Field[Any]):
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


class Bytes(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "Bytes[bytes]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "Bytes[bytes | None]", *, null: Literal[True], **kw: Any) -> None: ...

    kind = "bytes"

    def to_python(self, v):
        if v is None or type(v) is bytes:
            return v
        return v.read() if hasattr(v, "read") else bytes(v)

    def clean(self, v):
        if not isinstance(v, (bytes, bytearray, memoryview)):
            raise ValueError("must be bytes")
        return bytes(v)


class UUID(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "UUID[_uuid.UUID]", *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "UUID[_uuid.UUID | None]", *, null: Literal[True], **kw: Any) -> None: ...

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


class ForeignKey(Field[_T]):
    if TYPE_CHECKING:
        @overload
        def __init__(self: "ForeignKey[_M]", to: "type[_M]", related_name: str | None = None, on_delete: str = "CASCADE",
                     *, null: Literal[False] = False, **kw: Any) -> None: ...
        @overload
        def __init__(self: "ForeignKey[_M | None]", to: "type[_M]", related_name: str | None = None,
                     on_delete: str = "CASCADE", *, null: Literal[True], **kw: Any) -> None: ...
        @overload
        def __init__(self: "ForeignKey[Any]", to: str, related_name: str | None = None, on_delete: str = "CASCADE",
                     **kw: Any) -> None: ...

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
            from .model import Model
            self.to = Model._registry[self.to]
        return self.to

    def bind(self, model, name):
        super().bind(model, name)
        self.column = name + "_id"
        self.attr = name + "_id"
        from .model import Model, _ForwardDescriptor
        setattr(model, name, _ForwardDescriptor(self))  # book.author -> the Author
        setattr(model, self.attr, self)                  # Book.author_id -> the column, book.author_id -> its value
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
        from .model import _ReverseDescriptor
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
