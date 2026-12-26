"""hayabusa.schema: typed schemas that check what comes in and what goes out.

    from datetime import date
    from decimal import Decimal
    from hayabusa import schema

    class BookIn(schema.Schema):
        title: str = schema.field(min_length=1, max_length=200)
        price: Decimal = schema.field(min=0)
        author_id: int
        tags: list[str] = []
        published: date | None = None

    class BookOut(schema.Schema):
        id: int
        title: str
        price: Decimal

    @app.post("/books")
    def create_book(c):
        data = BookIn.parse(c.req.json())           # bad input answers 422 {"errors": {"price": "must be ..."}}
        book = Book.create(**data.to_dict())
        return c.json(BookOut.dump(book), 201)      # only the declared fields leave; a mismatch is a 500

Field types: str, int, float, bool, Decimal, datetime, date, time, UUID, Enum classes, Literal[...], Any,
list[X], dict[str, X], X | None, unions, other Schema classes, and Annotated[X, schema.field(...)].
Text is converted where it is unambiguous ("12" -> 12, "2026-01-31" -> date), so the same schema reads
JSON bodies, query strings and forms. Unknown keys are ignored.
"""
import collections
import copy
import datetime as _dt
import decimal as _decimal
import enum
import math
import re
import types
import typing
import uuid as _uuid

from .server import HTTPException, _dumps

__all__ = ["Schema", "field", "ValidationError"]

_MISSING = object()
_MAX_ERRORS = 100  # per list or dict: a body of a million bad items must not become a million messages
_Field = collections.namedtuple("_Field", "default min max min_length max_length pattern message")


class ValidationError(HTTPException):
    """Client data did not fit a schema. errors is {field path: message}, e.g. {"tags.0": "must be a string"}.
    Uncaught, it answers 422 with {"errors": {...}} as JSON."""
    ctype = b"application/json"

    def __init__(self, errors):
        super().__init__(422, _dumps({"errors": errors}).decode())
        self.errors = errors


class _Bad(ValueError):
    """several errors below one value: {path below it: message}"""

    def __init__(self, errors):
        self.errors = errors


def _errors(e):
    return e.errors if isinstance(e, _Bad) else {"": str(e)}


def _under(key, e):
    """the errors of one item, with its key put in front of their paths"""
    return {"%s.%s" % (key, k) if k else str(key): m for k, m in _errors(e).items()}


def field(default=_MISSING, *, min=None, max=None, min_length=None, max_length=None, pattern=None, message=None):
    """Rules for a field:  title: str = schema.field(min_length=1, max_length=200)
    default: the value when the field is not sent (a callable is called for it); without one the field is required.
    min, max: bounds of a number or date. min_length, max_length: of a string, list or dict.
    pattern: a regular expression the whole string must match.
    message: your own text for a value of the wrong type or one that breaks a rule."""
    return _Field(default, min, max, min_length, max_length, pattern, message)


# ---- converters: function(value) -> checked value, or ValueError with the message ------------------------
def _str(v):
    if type(v) is not str:
        raise ValueError("must be a string")
    return v


def _int(v):
    if type(v) is str:  # query strings and forms carry numbers as text
        try:
            return int(v)
        except ValueError:
            pass
    if type(v) is bool or not isinstance(v, int):
        raise ValueError("must be an integer")
    return v


def _float(v):
    if type(v) is not bool and isinstance(v, (int, float, str, _decimal.Decimal)):
        try:
            f = float(v)
        except (ValueError, OverflowError):
            f = math.nan
        if math.isfinite(f):
            return f
    raise ValueError("must be a number")


_BOOLS = {"true": True, "1": True, "on": True, "false": False, "0": False, "off": False}


def _bool(v):
    if type(v) is str:
        v = _BOOLS.get(v.lower())
    if type(v) is not bool:
        raise ValueError("must be true or false")
    return v


def _dec(v):
    if type(v) is not bool and isinstance(v, (int, float, str, _decimal.Decimal)):
        try:
            d = _decimal.Decimal(str(v))  # str(): 12.1 means 12.1, not its binary neighbour
        except _decimal.InvalidOperation:
            d = None
        if d is not None and d.is_finite():
            return d
    raise ValueError("must be a decimal number")


def _iso(tp, what):
    def conv(v):
        if type(v) is str:
            try:  # Python 3.10 does not read the "Z" suffix
                v = tp.fromisoformat(v[:-1] + "+00:00" if tp is not _dt.date and v.endswith("Z") else v)
            except ValueError:
                pass
        if type(v) is not tp:
            raise ValueError("must be %s in ISO 8601 format" % what)
        return v
    return conv


def _uuid_(v):
    if type(v) is str:
        try:
            v = _uuid.UUID(v)
        except ValueError:
            pass
    if not isinstance(v, _uuid.UUID):
        raise ValueError("must be a UUID")
    return v


_LEAF = {str: _str, int: _int, float: _float, bool: _bool, _decimal.Decimal: _dec, _uuid.UUID: _uuid_,
         _dt.datetime: _iso(_dt.datetime, "a date and time"), _dt.date: _iso(_dt.date, "a date"),
         _dt.time: _iso(_dt.time, "a time")}


def _each(pairs, item):
    """convert every (key, value) -> [(key, converted)]; the errors of all items are reported together"""
    out, errors = [], {}
    for k, x in pairs:
        try:
            out.append((k, item(x)))
        except ValueError as e:
            errors.update(_under(k, e))
            if len(errors) >= _MAX_ERRORS:
                break
    if errors:
        raise _Bad(errors)
    return out


def _ruled(conv, f):
    """conv plus the rules of a field()"""
    match = re.compile(f.pattern).fullmatch if f.pattern is not None else None

    def check(v):
        v = conv(v)
        if v is None:
            return v
        try:
            low, high = f.min is not None and v < f.min, f.max is not None and v > f.max
        except TypeError:  # Python does not compare a date or time that has a UTC offset with one that has none
            if not isinstance(v, (_dt.datetime, _dt.time)):
                raise
            raise ValueError("must %s a UTC offset" % ("have" if v.tzinfo is None else "not have")) from None
        if low:
            raise ValueError("must be at least %s" % f.min)
        if high:
            raise ValueError("must be at most %s" % f.max)
        if f.min_length is not None and len(v) < f.min_length:
            raise ValueError("length must be at least %d" % f.min_length)
        if f.max_length is not None and len(v) > f.max_length:
            raise ValueError("length must be at most %d" % f.max_length)
        if match is not None and not match(v):
            raise ValueError("has the wrong format")
        return v
    if f.message is None:
        return check

    def custom(v):
        try:
            return check(v)
        except _Bad:  # errors of the items below keep their own paths and messages
            raise
        except ValueError:
            raise ValueError(f.message) from None
    return custom


def _conv(tp):
    """type hint -> converter"""
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if tp is typing.Any:
        return lambda v: v
    if origin is typing.Annotated:
        conv = _conv(args[0])
        for f in args[1:]:
            if isinstance(f, _Field):
                conv = _ruled(conv, f)
        return conv
    if origin is typing.Union or origin is types.UnionType:
        convs = [_conv(a) for a in args if a is not type(None)]
        nullable = len(convs) < len(args)

        def union(v):
            if v is None and nullable:
                return None
            first = None
            for conv in convs:
                try:
                    return conv(v)
                except ValueError as e:
                    first = first or e
            raise first
        return union
    if origin is typing.Literal:
        def literal(v):
            if v not in args:
                raise ValueError("must be one of: " + ", ".join(map(str, args)))
            return v
        return literal
    if tp is list or origin is list:
        item = _conv(args[0]) if args else _conv(typing.Any)

        def list_(v):  # any iterable but text and dicts, so dump() takes a QuerySet too
            if isinstance(v, (str, bytes, dict)) or not hasattr(v, "__iter__"):
                raise ValueError("must be a list")
            return [x for _, x in _each(enumerate(v), item)]
        return list_
    if tp is dict or origin is dict:
        item = _conv(args[1]) if args else _conv(typing.Any)

        def dict_(v):
            if not isinstance(v, dict):
                raise ValueError("must be an object")
            return dict(_each(v.items(), item))
        return dict_
    if origin is None and isinstance(tp, type):
        if tp in _LEAF:
            return _LEAF[tp]
        if issubclass(tp, Schema):
            return tp._new
        if issubclass(tp, enum.Enum):
            def enum_(v):
                try:
                    return v if isinstance(v, tp) else tp(v)
                except ValueError:
                    raise ValueError("must be one of: " + ", ".join(str(m.value) for m in tp)) from None
            return enum_
    raise TypeError("hayabusa.schema does not support the type %r (use typing.Any to skip the check)" % (tp,))


def _plain(v):
    """checked values -> plain dicts and lists, ready for c.json() or Model(**values)"""
    if isinstance(v, Schema):
        v = v.__dict__
    if type(v) is dict:
        return {k: _plain(x) for k, x in v.items()}
    if type(v) is list:
        return [_plain(x) for x in v]
    return v.value if isinstance(v, enum.Enum) else v


class Schema:
    """Declare fields as annotations. A field with a default is optional."""

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        try:
            cls._fields()
        except NameError:  # an annotation names a class defined later: read on first use
            pass

    @classmethod
    def _fields(cls):
        """-> [(name, converter, default)], built once per class"""
        fields = cls.__dict__.get("_spec")
        if fields is None:
            fields = []
            for name, tp in typing.get_type_hints(cls, include_extras=True).items():
                if hasattr(Schema, name):
                    raise TypeError("%s: the field name %r is taken by Schema" % (cls.__name__, name))
                conv, default = _conv(tp), getattr(cls, name, _MISSING)
                if isinstance(default, _Field):
                    conv, default = _ruled(conv, default), default.default
                fields.append((name, conv, default))
            cls._spec = fields
        return fields

    @classmethod
    def _load(cls, src, partial=False):
        """a dict or an object with attributes -> {field: checked value}"""
        if isinstance(src, dict):
            get = src.get
        elif src is None or isinstance(src, (str, bytes, int, float, list, tuple)):
            raise ValueError("must be an object")  # never read fields from these: "abc".title is a method
        else:
            def get(name, default):
                return getattr(src, name, default)
        out, errors = {}, {}
        for name, conv, default in cls._fields():
            v = get(name, _MISSING)
            if v is _MISSING:
                if partial:
                    continue
                if default is _MISSING:
                    errors[name] = "is required"
                else:
                    out[name] = default() if callable(default) else copy.deepcopy(default)
                continue
            try:
                out[name] = conv(v)
            except ValueError as e:
                errors.update(_under(name, e))
        if errors:
            raise _Bad(errors)
        return out

    @classmethod
    def _new(cls, src):
        self = object.__new__(cls)
        self.__dict__.update(cls._load(src))
        return self

    def __init__(self, **values):
        try:
            self.__dict__.update(self._load(values))
        except ValueError as e:
            raise ValidationError(_errors(e)) from None

    @classmethod
    def parse(cls, data):
        """client data (c.req.json(), c.req.query(), c.req.parseBody()) -> instance, or ValidationError (422)"""
        try:
            return cls._new(data)
        except ValueError as e:
            raise ValidationError(_errors(e)) from None
        except RecursionError:  # a schema that contains itself, sent nested very deep
            raise ValidationError({"": "nested too deeply"}) from None

    @classmethod
    def partial(cls, data):
        """for PATCH: check only the fields that were sent -> dict of them, or ValidationError (422)"""
        try:
            return _plain(cls._load(data, partial=True))
        except ValueError as e:
            raise ValidationError(_errors(e)) from None
        except RecursionError:
            raise ValidationError({"": "nested too deeply"}) from None

    @classmethod
    def dump(cls, obj):
        """a dict, model instance or other object -> plain dict of the declared fields only.
        A value that does not fit is a bug in the app, not bad input: TypeError (a 500), not a 422."""
        try:
            return _plain(cls._load(obj))
        except ValueError as e:
            raise TypeError("response does not match %s: %s" % (
                cls.__name__, "; ".join("%s: %s" % kv for kv in _errors(e).items()))) from None

    def to_dict(self):
        return _plain(self)

    def __repr__(self):
        return "%s(%s)" % (type(self).__name__, ", ".join("%s=%r" % kv for kv in self.__dict__.items()))
