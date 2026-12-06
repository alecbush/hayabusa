# Schemas

`hayabusa.schema` checks data against a class you declare with type annotations. Use it on the way in, to validate what a client sent, and on the way out, to control what a response contains. It needs no extra package.

```python
from datetime import date
from decimal import Decimal

from hayabusa import schema


class BookIn(schema.Schema):
    title: str = schema.field(min_length=1, max_length=200)
    price: Decimal = schema.field(min=0)
    author_id: int
    tags: list[str] = []
    published: date | None = None
```

A field with a default is optional. A field without one is required.

## Validating input

`parse()` takes the data and returns an instance with the checked values as attributes:

```python
@app.post("/books")
@threaded
def create_book(c):
    data = BookIn.parse(c.req.json())
    book = Book.objects.create(**data.to_dict())
    return c.json(book, 201)
```

Keys the schema does not declare are ignored, so only the fields you list reach your code.

When the data does not fit, `parse()` raises `schema.ValidationError`. If you do not catch it, the client gets a `422` that names every wrong field:

```json
{"errors": {"title": "is required", "price": "must be at least 0", "tags.1": "must be a string"}}
```

The key is the path to the value: `tags.1` is the second tag and `author.name` is a field of a nested schema. A body that is not a JSON object is reported under the empty key `""`.

To answer in another shape, catch the exception in the handler or in a middleware and read `err.errors`. `ValidationError` is an `HTTPException`, so it does not reach `app.onError`. Raise it yourself for a check a schema cannot express:

```python
if data.end < data.start:
    raise schema.ValidationError({"end": "must not be before start"})
```

### Query strings and forms

Query strings and forms carry every value as text, so text is converted where the meaning is clear: `"12"` fits an `int`, `"true"` a `bool`, `"2026-01-31"` a `date`. The same schema therefore reads all three sources:

```python
class Search(schema.Schema):
    q: str = ""
    page: int = schema.field(1, min=1)
    in_stock: bool = False

Search.parse(c.req.query())        # /books?q=go&page=2
Search.parse(c.req.parseBody())    # a form post
```

`c.req.query()` holds the first value of each parameter. Read a repeated parameter with `c.req.queries("tag")`.

### Partial updates

For a `PATCH`, `partial()` checks only the fields that were sent and returns them as a dict. Required fields may be absent and defaults are not filled in.

```python
@app.patch("/books/:id{[0-9]+}")
@threaded
def update_book(c):
    book = Book.objects.get(id=int(c.req.param("id")))
    for name, value in BookIn.partial(c.req.json()).items():
        setattr(book, name, value)
    return c.json(book.save())
```

## Checking output

Declare what a response may contain and pass the object through `dump()`. It accepts a dict, a model instance or any object with attributes, and returns a plain dict of the declared fields only. A field you did not declare, such as a password hash, cannot leak.

```python
class UserOut(schema.Schema):
    id: int
    name: str
    joined: datetime


@app.get("/users/:id{[0-9]+}")
@threaded
def user(c):
    return c.json(UserOut.dump(User.objects.get(id=int(c.req.param("id")))))
```

For a list, call it for each item: `[UserOut.dump(u) for u in users]`.

A value that does not fit the output schema is a bug in the app, not a mistake of the client. `dump()` therefore raises `TypeError`, which is logged and answered with a `500` like any other unhandled error.

## Field types

| Annotation | Accepts |
|---|---|
| `str` | a string |
| `int` | an integer, or text such as `"12"`. `true` and `1.5` are refused. |
| `float` | a number, or text such as `"1.5"`. NaN and infinity are refused. |
| `bool` | `true` or `false`, or the text `true`, `false`, `1`, `0`, `on`, `off` |
| `Decimal` | a number or text. NaN and infinity are refused. |
| `datetime`, `date`, `time` | text in ISO 8601 format |
| `UUID` | text in UUID format |
| an `Enum` class | one of its values |
| `Literal["a", "b"]` | one of the listed values |
| `list[X]` | a list whose items fit `X` |
| `dict[str, X]` | an object whose values fit `X` |
| `X \| None` | `X` or null |
| `X \| Y` | the first of the types that fits, tried in the order written |
| another `Schema` class | an object that fits that schema |
| `Any` | anything, unchecked |

Any other annotation raises `TypeError` when the class is defined. A schema may refer to itself or to a class defined later by writing the name in quotes: `parent: "Category | None" = None`.

## Rules

`schema.field()` adds rules to a field. Its first argument is the default.

| Rule | Meaning |
|---|---|
| `min`, `max` | bounds of a number, date or time, both inclusive |
| `min_length`, `max_length` | length of a string, list or dict |
| `pattern` | a regular expression that the whole string must match |
| `message` | your own error text for this field |

```python
class Signup(schema.Schema):
    email: str = schema.field(max_length=200, pattern=r"[^@\s]+@[^@\s]+")
    age: int = schema.field(min=13)
    plan: str = schema.field("free", pattern="free|pro")
    tags: list[str] = schema.field(default=list, max_length=10)
```

A default that is callable, such as `list` or `uuid.uuid4`, is called for each new value. Other defaults are copied, so `tags: list[str] = []` is safe.

### Your own error message

`message` replaces the built-in text when the value has the wrong type or breaks a rule of the field:

```python
class Signup(schema.Schema):
    email: str = schema.field(pattern=r"[^@\s]+@[^@\s]+", message="must be an email address")
    age: int = schema.field(min=18, message="you must be 18 or older")
```

```json
{"errors": {"email": "must be an email address", "age": "you must be 18 or older"}}
```

A missing field is still reported as `is required`, and the items of a list keep their own messages.

To put a rule on the items of a list, annotate the item type:

```python
from typing import Annotated

Tag = Annotated[str, schema.field(min_length=1, max_length=30)]

class Post(schema.Schema):
    tags: list[Tag] = []
```

## Working with instances

| Call | Result |
|---|---|
| `BookIn.parse(data)` | an instance, or `ValidationError` |
| `BookIn(title="Go", price=12, author_id=1)` | the same, from keyword arguments |
| `BookIn.partial(data)` | a dict of the fields that were sent |
| `BookOut.dump(obj)` | a plain dict of the declared fields, or `TypeError` |
| `book.to_dict()` | the instance as a plain dict; nested schemas become dicts and enum members their values |

`c.json()` accepts an instance directly.

Schemas and ORM models are separate on purpose: a model describes a table, and a schema describes one request or response. The ORM still validates on save, and its `orm.ValidationError` is a different exception that you map to a response in `app.onError` (see [ORM](orm.md)).

Names used by `Schema` itself (`parse`, `partial`, `dump`, `to_dict`) cannot be field names.
