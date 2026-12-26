# hayabusa API reference: schemas, templates, middleware

Part of the hayabusa agent skill (see SKILL.md). Generated from the source and checked by running every example.

## Schemas (hayabusa.schema)

```python
from hayabusa import schema   # public names: schema.Schema, schema.field, schema.ValidationError
```

Typed classes that validate and convert client data (input) and filter what a response contains (output). No extra package needed. There are no route decorators: call `parse()` / `partial()` / `dump()` inside the handler.

### Schema

```python
from hayabusa import schema

class BookIn(schema.Schema):
    title: str = schema.field(min_length=1, max_length=200)   # required, with rules
    author_id: int                                             # required
    tags: list[str] = []                                       # optional, default []
```

- Fields are class annotations. A field with a default (plain value or `field(default)`) is optional. A field with no default is required, even if its type allows `None`.
- Subclasses inherit fields. Base fields come first.
- Field names that are attributes of `Schema` (`parse`, `partial`, `dump`, `to_dict`, plus private and dunder names) raise `TypeError` at class definition: `X: the field name 'parse' is taken by Schema`.
- An unsupported annotation raises `TypeError` at class definition: `hayabusa.schema does not support the type set[int] (use typing.Any to skip the check)`. If the annotation names a class not yet defined (a string forward reference), the check happens on first use instead.
- Unknown keys in the input are ignored.
- Defaults are not validated or converted. A callable default is called for every new instance (`default=list`, `default=lambda: uuid.uuid4().hex`). Any other default is `copy.deepcopy`-ed, so `tags: list[str] = []` is safe.

| Member | Signature | Returns | Raises |
|---|---|---|---|
| `parse` | `Cls.parse(data)` classmethod | instance with converted values as attributes | `ValidationError` (422) |
| constructor | `Cls(**values)` | same as `parse(values)` | `ValidationError` (422) |
| `partial` | `Cls.partial(data)` classmethod | `dict` of only the keys present in `data`, converted and checked; required fields may be missing; defaults are not filled in | `ValidationError` (422) |
| `dump` | `Cls.dump(obj)` classmethod | plain `dict` of the declared fields only | `TypeError` (a 500), never `ValidationError` |
| `to_dict` | `inst.to_dict()` | plain `dict`; nested schemas become dicts, enum members become their `.value` | none |
| `__repr__` | `repr(inst)` | `BookIn(title='Go', author_id=1, tags=[])` | none |

Input accepted by `parse` / `partial` / `dump`:
- `parse` and `partial`: a `dict`. Anything else that is `None`, `str`, `bytes`, `int`, `float`, `list` or `tuple` gives `{"": "must be an object"}`. Other objects are read by attribute (`getattr`).
- `dump`: a `dict`, a model instance or any object; fields are read with `getattr(obj, name)` (properties work). A missing attribute falls back to the field default; with no default it is an error. Nested schema fields and `list[Schema]` fields read nested objects and any iterable (e.g. an ORM QuerySet) the same way.
- `partial` and `dump` return converted values, not JSON text: `Decimal`, `datetime`, `UUID` objects stay as objects (enums become `.value`). `c.json()` serializes them: `datetime`/`date`/`time` to ISO 8601 strings, `Decimal` and `UUID` to strings.
- `c.json(instance)` works directly: the JSON encoder calls `to_dict()`.
- Instances are plain mutable objects. `==` compares identity (no `__eq__`).

### field(...)

```text
schema.field(default=<missing>, *, min=None, max=None, min_length=None, max_length=None, pattern=None, message=None)
```

| Argument | Meaning |
|---|---|
| `default` (positional or keyword) | value when the key is absent. Omitted: the field is required. Callable: called per instance. |
| `min`, `max` | inclusive bounds, compared with `<` / `>`. For numbers, `Decimal`, dates, times. Error: `must be at least {min}` / `must be at most {max}`. A datetime or time with a UTC offset against a bound without one, or the reverse: `must not have a UTC offset` / `must have a UTC offset`. |
| `min_length`, `max_length` | inclusive bounds on `len()` of a string, list or dict. Error: `length must be at least {n}` / `length must be at most {n}`. |
| `pattern` | regex string; the whole string must match (`re.fullmatch`). Error: `has the wrong format`. |
| `message` | replaces the built-in message for a wrong type or a broken rule of this field. Does not replace `is required`, and does not replace the per-item errors of a list/dict/nested schema (those keep their own paths and messages). |

- Rules run after type conversion, in this order: `min`, `max`, `min_length`, `max_length`, `pattern`. Only the first failure is reported per field.
- A `None` value (allowed by `X | None`) skips all rules.
- Rules on a type they do not fit crash with a Python `TypeError` (a 500), not a validation error: `pattern` or `min_length` on an `int` field, `min` on a list field.
- Rules on list items or dict values: use `Annotated`.

```python
from typing import Annotated
from hayabusa import schema

Tag = Annotated[str, schema.field(min_length=1, max_length=30)]

class Post(schema.Schema):
    tags: list[Tag] = schema.field(default=list, max_length=3)

try:
    Post.parse({"tags": ["ok", ""]})
except schema.ValidationError as e:
    print(e.errors)   # {'tags.1': 'length must be at least 1'}
```

### Supported annotations

Text is converted where unambiguous, so one schema reads JSON bodies, query strings and forms.

| Annotation | Accepts | Refuses (message) |
|---|---|---|
| `str` | `str` only, unchanged (no strip) | anything else: `must be a string` |
| `int` | `int`; text parsed by `int()` (`"12"`, `" 12 "`, `"1_000"`) | `bool`, `float` (even `1.0`), `"1.0"`, `None`: `must be an integer` |
| `float` | `int`, `float`, `Decimal`, numeric text (`"1e3"`); always returns `float` | `bool`, NaN, infinity, bad text: `must be a number` |
| `bool` | `True`/`False`; text `true/false/1/0/on/off` (case-insensitive) | JSON numbers `1`/`0`, `"yes"`: `must be true or false` |
| `decimal.Decimal` | `int`, `float` (via `str()`, so `12.1` stays `12.1`), `Decimal`, numeric text | `bool`, NaN, infinity: `must be a decimal number` |
| `datetime.datetime` | `datetime` object; ISO 8601 text (`"2026-01-31T10:00:00Z"`, `Z` = UTC; `"2026-01-31"` gives midnight) | `must be a date and time in ISO 8601 format` |
| `datetime.date` | `date` object (exact type: a `datetime` object is refused); ISO text `"2026-01-31"` or `"20260131"` | text with a time part: `must be a date in ISO 8601 format` |
| `datetime.time` | `time` object; ISO text `"10:30"` | `must be a time in ISO 8601 format` |
| `uuid.UUID` | `UUID` object; UUID text | `must be a UUID` |
| an `Enum` subclass | a member, or a value (`Color("red")`); stored as the member | names (`"RED"`); for `IntEnum` the text `"2"`: `must be one of: red, blue` |
| `typing.Literal[a, b]` | values `in (a, b)`; no conversion (`Literal[1, 2]` refuses `"1"`) | `must be one of: a, b` |
| `list[X]`, `typing.List[X]`, bare `list` (= `list[Any]`) | any iterable except `str`, `bytes`, `dict` (tuples, generators, QuerySets); returns a `list` | `must be a list`; item errors at `name.<index>` |
| `dict[K, V]`, bare `dict` | `dict`; values checked against `V`; keys not checked or converted | `must be an object`; value errors at `name.<key>` |
| `X \| None`, `Optional[X]` | `None` or `X` | |
| `X \| Y`, `Union[X, Y]` | first type that converts, tried in written order (`int \| str` turns `"12"` into `12`) | message of the first type's failure |
| another `Schema` subclass | a dict (or object) fitting it; stored as an instance | nested errors at `name.<field>` |
| `typing.Any` | anything, unchecked | |
| `Annotated[X, schema.field(...)]` | `X` plus the rules | |
| string forward ref | `parent: "Category \| None" = None`, `kids: "list[Later]" = []` | resolved on first use |

Not supported (`TypeError` at definition): `set`, `tuple`, `frozenset`, `bytes`, `ClassVar`, `TypedDict`, dataclasses, any other class.

```python
import enum, uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Optional
from hayabusa import schema

class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"

class Author(schema.Schema):
    name: str

class Item(schema.Schema):
    id: uuid.UUID
    qty: int = schema.field(1, min=1)
    price: Decimal = schema.field(min=0)
    color: Color = Color.RED
    size: Literal["S", "M", "L"] = "M"
    on_sale: bool = False
    released: date | None = None
    updated: Optional[datetime] = None
    meta: dict[str, int] = {}
    author: Author | None = None
    extra: Any = None

it = Item.parse({"id": "12345678-1234-5678-1234-567812345678", "qty": "3", "price": 9.9,
                 "color": "blue", "on_sale": "on", "released": "2026-01-31",
                 "meta": {"w": "2"}, "author": {"name": "Ann"}})
print(it.qty, it.price, it.color, it.author.name)   # 3 9.9 Color.BLUE Ann
print(it.to_dict()["color"])                        # blue
```

### Validating requests

| Source | Call | Notes |
|---|---|---|
| JSON body | `Cls.parse(c.req.json())` | invalid JSON: `c.req.json()` raises `HTTPException(400, "invalid JSON body")` (text/plain) before the schema runs |
| query string | `Cls.parse(c.req.query())` | `c.req.query()` holds the first value of each key, all `str` |
| repeated query key | `Cls.parse({"tag": c.req.queries("tag")})` | `c.req.query()` never yields a list, so a `list[...]` field fed from it fails with `must be a list` |
| form | `Cls.parse(c.req.parseBody())` | urlencoded or multipart; non-form content type: `HTTPException(415)` |
| PATCH | `Cls.partial(c.req.json())` | returns a dict of sent fields |
| path params | `Cls.parse(c.req.param())` | dict of `str` |

```python
import json
from decimal import Decimal
from hayabusa import Hayabusa, schema

app = Hayabusa()

class BookIn(schema.Schema):
    title: str = schema.field(min_length=1, max_length=200)
    price: Decimal = schema.field(min=0)
    tags: list[str] = []

class BookOut(schema.Schema):
    id: int
    title: str
    price: Decimal

class Search(schema.Schema):
    q: str = ""
    page: int = schema.field(1, min=1)
    in_stock: bool = False

@app.post("/books")
def create(c):
    data = BookIn.parse(c.req.json())
    row = {"id": 1, **data.to_dict(), "password_hash": "x"}
    return c.json(BookOut.dump(row), 201)        # password_hash is dropped

@app.patch("/books/:id")
def patch(c):
    return c.json(BookIn.partial(c.req.json()))   # only sent keys

@app.get("/search")
def search(c):
    return c.json(Search.parse(c.req.query()))    # instance -> JSON via to_dict()

J = {"Content-Type": "application/json"}
print(app.request("/books", method="POST", headers=J, body=json.dumps({"title": "Go", "price": "12.5"})))
# (201, {...}, b'{"id":1,"title":"Go","price":"12.5"}')      Decimal is sent as a JSON string
print(app.request("/books", method="POST", headers=J, body=json.dumps({"title": "", "price": -1, "tags": [1]}))[2])
# b'{"errors":{"title":"length must be at least 1","price":"must be at least 0","tags.0":"must be a string"}}'
print(app.request("/books/1", method="PATCH", headers=J, body='{"price": "3"}')[2])   # b'{"price":"3"}'
print(app.request("/search?q=go&page=2&in_stock=on")[2])   # b'{"q":"go","page":2,"in_stock":true}'
print(app.request("/search?page=0")[:3:2])                  # (422, b'{"errors":{"page":"must be at least 1"}}')
```

### Validating responses

`dump(obj)` filters to declared fields and checks them. A mismatch is an app bug: it raises `TypeError("response does not match BookOut: id: must be an integer; price: is required")`, which goes to `app.onError` (default: logged, `500 Internal Server Error`). For a list: `[Out.dump(x) for x in rows]`, or declare a wrapper schema with `items: list[Out]`.

### ValidationError

```text
class ValidationError(HTTPException):
    def __init__(self, errors: dict[str, str]): ...
    errors   # {path: message}
    status   # 422
    message  # '{"errors":{...}}' (JSON text)
    ctype    # b"application/json"
```

- Raised by `parse`, `partial` and the constructor. Contains every failing field (max 100 entries per list or dict).
- Paths: `"title"`, `"tags.1"` (list index), `"meta.w"` (dict key), `"author.name"` (nested schema), `""` (input not an object).
- Fixed messages: `is required`, `must be an object`, `must be a list`, plus those in the tables above.
- Uncaught, it becomes `422` with body `{"errors": {...}}` and `Content-Type: application/json`. Headers already set on `c` (e.g. by middleware) are kept.
- It is an `HTTPException`, so `app.onError` never sees it. To change the shape, catch it in a middleware or handler.
- Raise it yourself for cross-field checks: `raise schema.ValidationError({"end": "must not be before start"})`.

```python
import json
from hayabusa import Hayabusa, schema

app = Hayabusa()

@app.use
def reshape_422(c, next):
    try:
        return next()
    except schema.ValidationError as e:
        return c.json({"detail": [{"loc": k, "msg": m} for k, m in e.errors.items()]}, 400)

class Range(schema.Schema):
    start: int
    end: int

@app.post("/r")
def r(c):
    data = Range.parse(c.req.json())
    if data.end < data.start:
        raise schema.ValidationError({"end": "must not be before start"})
    return c.json(data)

J = {"Content-Type": "application/json"}
print(app.request("/r", method="POST", headers=J, body="{}")[2])
# b'{"detail":[{"loc":"start","msg":"is required"},{"loc":"end","msg":"is required"}]}'
print(app.request("/r", method="POST", headers=J, body=json.dumps({"start": 5, "end": 1}))[2])
# b'{"detail":[{"loc":"end","msg":"must not be before start"}]}'
```

### Pitfalls (schema)

- `x: int | None` without a default is required; it only allows `null`. Write `x: int | None = None` for optional.
- Defaults are not checked: `n: int = "oops"` yields `"oops"`.
- Union order matters: `int | str` turns `"12"` into `12`. Put `str` first to keep text.
- `bool` refuses JSON `1`/`0`; only `true`/`false` or the text forms.
- `int` refuses `1.0`; `date` refuses `datetime` objects and text with a time part.
- `Literal[1, 2]` and `IntEnum` fields refuse query-string text `"1"`. Use `int` with `min`/`max`, or convert first.
- Enums match by value, not by name.
- `list[...]` from `c.req.query()` always fails; use `c.req.queries(name)`.
- `pattern`, `min_length`, `min` on an incompatible type raise a Python `TypeError` (500), not a 422.
- `dump()` raises `TypeError` (500), not `ValidationError`. A field name that is a method on the object (`getattr` returns a bound method) fails conversion.
- `partial()` returns a `dict`, not an instance.
- `ValidationError` bypasses `app.onError`.
- `c.json({"c": Color.RED})` fails without orjson (the stdlib encoder has no Enum support); pass `to_dict()` / `dump()` output, which holds `.value`.
- Decimal values go out as JSON strings (`"12.5"`).
- `dict[int, X]` does not convert keys.

## Templates (hayabusa.templates)

```python
from hayabusa.templates import template, Templates, TemplateError   # public names
```

A template compiles once to Python code. Expressions and block headers are plain Python. Templates are trusted code: never build one from user input. Values passed in are escaped on output.

### template(src, name="template")

Compile a string. Returns `render(**values) -> str`. `name` appears in error messages. Supports only `{{ }}`, `{{! }}`, `| json` and `{% %}` control statements; `include`, `extends` and `block` work only through `Templates`.

```python
from hayabusa.templates import template
render = template("<p>Hello {{ name }}</p>")
print(render(name="<Ann>"))   # <p>Hello &lt;Ann&gt;</p>
```

Raises `TemplateError` at compile time; errors inside expressions (`NameError`, `KeyError`, ...) are raised at render time as the plain Python exception.

### Templates(directory, reload=False)

| Member | Meaning |
|---|---|
| `Templates(directory, reload=False)` | template files under `directory` (stored as `os.path.realpath`). Compiled on first use, cached per name. |
| `.directory` | absolute real path |
| `.reload` | `True`: before each use, re-stat the file and every file it includes/extends; recompile if any mtime changed. `False`: compile once per process. |
| `.get(name)` | compiled `render(**values)` function |
| `.render(name, /, **values)` | `str`. `name` is positional-only, so a value may be called `name`. |

`name` is a path relative to `directory` (`"emails/welcome.txt"`). A name resolving outside `directory` raises `TemplateError("<name>: outside the template directory")`. A missing file raises `TemplateError("template '<name>' not found in <dir>")`. Files are read as UTF-8.

### Use from an app

- `app.templates`: a `Templates` for `<app.root>/templates`, created on first access with `reload=app.debug`. `app.root` defaults to the directory of the file that created the app (`Hayabusa(root=...)` to change).
- `app.debug`: `Hayabusa(debug=True)`, or env `HAYABUSA_DEBUG=1` (set by `hayabusa dev`). Also puts tracebacks in 500 responses: never in production.
- Replace it: `app.templates = Templates("/srv/shared/templates", reload=True)`.
- `c.render(name, /, **values)` returns `(status, body, "text/html; charset=UTF-8")`. Status is `c._status`: call `c.status(404)` before for another status. Headers set with `c.header()` are kept. It takes no `status=`/`headers=` arguments. Nothing is injected into the template: pass `session`, `request` etc. explicitly.
- A `TemplateError` or render-time exception in a handler becomes a 500 via `app.onError`.

```python
import os, tempfile
from hayabusa import Hayabusa
from hayabusa.templates import Templates

d = tempfile.mkdtemp()
files = {
    "base.html": '<title>{% block title %}My site{% endblock %}</title>\n'
                 '{% include "partials/nav.html" %}\n'
                 '<main>{% block content %}<p>default</p>{% endblock %}</main>\n'
                 '<footer>{% block footer %}(c) {% block year %}2026{% endblock %}{% endblock %}</footer>\n',
    "partials/nav.html": '<nav>{% for label, href in nav %}<a href="{{ href }}">{{ label }}</a>{% end %}</nav>',
    "post.html": '{% extends "base.html" %}\n'
                 '{% block title %}{{ post["title"] }}{% endblock %}\n'
                 '{% block content %}<h1>{{ post["title"] }}</h1>{{! post["body_html"] }}{% endblock %}\n'
                 '{% block year %}2027{% endblock %}\n',
}
for name, src in files.items():
    os.makedirs(os.path.dirname(os.path.join(d, name)), exist_ok=True)
    with open(os.path.join(d, name), "w") as f:
        f.write(src)

app = Hayabusa()
app.templates = Templates(d, reload=True)

@app.get("/")
def home(c):
    c.header("Cache-Control", "no-store")
    return c.render("post.html", nav=[("Home", "/"), ("A&B", "/a?x=1&y=2")],
                    post={"title": "<Hi>", "body_html": "<b>bold</b>"})

status, headers, body = app.request("/")
print(status, headers["content-type"])   # 200 text/html; charset=UTF-8
print(body.decode())
# <title>&lt;Hi&gt;</title>
# <nav><a href="/">Home</a><a href="/a?x=1&amp;y=2">A&amp;B</a></nav>
# <main><h1>&lt;Hi&gt;</h1><b>bold</b></main>
# <footer>(c) 2027</footer>
```

### Syntax

| Write | Meaning |
|---|---|
| `{{ expr }}` | Python expression, `str()`-ed and HTML-escaped (`&`, `<`, `>`, `"`, `'` to `&amp; &lt; &gt; &quot; &#x27;`) |
| `{{! expr }}` | `str(expr)`, not escaped. Trusted HTML only. |
| `{{ expr \| json }}` | `json.dumps(expr)` with `<`, `>`, `&` as `< > &`. Safe inside `<script>`, not in attributes. `\| json` must be the last thing in the tag. |
| `{% for x in xs %}...{% end %}` | Python `for` |
| `{% if a %}...{% elif b %}...{% else %}...{% end %}` | Python `if` |
| `{% while cond %}...{% end %}` | Python `while` |
| `{% end %}`, `{% endfor %}`, `{% endif %}`, any tag starting with `end` | closes the innermost `for`/`if`/`while` |
| `{% include "path.html" %}` | `Templates` only. Pastes the file (path relative to the template directory, not to the including file). Double quotes and a literal name required. Block tags inside the included file are removed. |
| `{% extends "base.html" %}` | `Templates` only. Must be the first thing in the file (leading whitespace allowed). |
| `{% block name %}...{% endblock %}` | `Templates` only. A region a child may replace. `name` is `\w+`. |

Rules:
- Expressions see the passed values plus Python builtins (`len`, `enumerate`, `str.join`, `%` formatting, method calls, subscripts, ternaries all work).
- `json` is the only filter. Any other `|` is Python's bitwise or (`{{ a | b }}` with 1 and 2 prints `3`).
- `None` prints `None`; `True` prints `True`; bytes print `b&#x27;...&#x27;`.
- `{% else %}` after `{% for %}` is Python for-else: it runs when the loop was not broken, i.e. always (there is no `break`). For "empty list" output use `{% if not xs %}...{% end %}`.
- Only statements that open a block are allowed. Assignments, `{% set %}`, `{% break %}`, `{% continue %}`, `try/except`, `with`, macros are not supported (they give a misleading `TemplateError`, usually `1 block(s) not closed with {% end %}`).
- No comment syntax: `{# ... #}` is output literally. Use `{% if False %}...{% end %}`.
- No whitespace control: text, including newlines around tags, is output as written.
- Names `_o`, `_a`, `_e` are reserved; a value passed under those names is overwritten.
- A literal `{{` or `{%` in text always starts a tag. An expression must not contain `}}` (`{{ {'a': 1}['a'] }}` is fine, `{{ {'a': {'b': 1}} }}` is not).

```python
from hayabusa.templates import template

page = template(
    "<ul>{% for i, p in enumerate(posts, 1) %}"
    "<li class=\"{{ 'odd' if i % 2 else 'even' }}\">{{ i }}. {{ p['title'].upper() }}"
    "{% if p['tags'] %} <small>{{ ', '.join(p['tags']) }}</small>{% end %}</li>"
    "{% end %}</ul>"
    "{% if not posts %}<p>none</p>{% end %}"
    "<script>const posts = {{ posts | json }};</script>"
    "{{! raw }}")
print(page(posts=[{"title": "a<b", "tags": ["x"]}, {"title": "c", "tags": []}], raw="<hr>"))
# <ul><li class="odd">1. A&lt;B <small>x</small></li><li class="even">2. C</li></ul><script>const posts = [{"title": "a<b", "tags": ["x"]}, {"title": "c", "tags": []}];</script><hr>
```

### Inheritance

- Child: `{% extends "parent" %}` first, then `{% block %}` definitions. Text in the child outside blocks is ignored.
- A block the child defines replaces the parent's block body. A block the child does not define keeps the parent's content. A child block with no matching parent block is silently ignored.
- Blocks may nest. A child may override an inner block only (e.g. `year` inside `footer` above) or the outer one.
- Chains work (`sub.html` extends `post.html` extends `base.html`). Includes are expanded before inheritance, so `{% include %}` inside a child block works.
- There is no `super()`: a replaced block cannot include the parent's content.
- Include/extends depth over 20 raises `TemplateError("<name>: templates include or extend each other in a loop")`.

### TemplateError

`class TemplateError(Exception)`. Message starts with the template name. Raised at compile time (first `get`/`render`, or after a change with `reload=True`):

| Cause | Message |
|---|---|
| unclosed `for`/`if`/`while` | `<name>: N block(s) not closed with {% end %}` |
| `{% end %}`/`{% else %}`/`{% elif %}` with nothing open | `<name>: {% end %} has no open block` |
| Python syntax error in a tag | `<name>: <SyntaxError msg> in '<line>'` |
| `{% block %}` without `{% endblock %}` | `<name>: block 'a' is not closed with {% endblock %}` |
| stray `{% endblock %}` | `<name>: {% endblock %} without a block` |
| missing file | `template 'x.html' not found in /abs/dir` |
| path outside the directory | `<name>: outside the template directory` |
| include/extends loop | `<name>: templates include or extend each other in a loop` |

### Pitfalls (templates)

- An empty `for`/`if`/`while` body (`{% for x in xs %}{% end %}`, `{% if a %}{% else %}x{% end %}`) raises `TemplateError: ... expected an indented block`. Put at least one character (or a space) inside.
- `{% for %}...{% else %}` is for-else, not "if empty".
- `{% extends %}` not first in the file is treated as a Python statement and fails.
- Single-quoted or computed names in `include`/`extends` fail.
- Undefined names raise `NameError` at render time (500), not `TemplateError`. Pass every name the template uses.
- `| json` output is not safe in HTML attributes; `{{ }}` escaping is not safe in `<script>`, `style` or as a whole `javascript:` URL.
- `app.templates` is created with `reload=app.debug` on first access; changing `app.debug` afterwards has no effect.
- `c.render()` has no `status=`; use `c.status(code)` first.
- `template()` (string) does not support `include`/`extends`/`block`.

## Middleware (hayabusa.middleware)

```python
from hayabusa import middleware as mw   # public: cors, csrf, secure_headers, session, sign, unsign
```

Each factory returns a middleware `fn(c, next)`.

### Registering and order

| Call | Effect |
|---|---|
| `app.use(fn)` | all paths |
| `app.use("/api/*", fn)` | `/api` and everything below `/api/` |
| `app.use("/exact", fn)` | that path only |
| `app.use("*", fn)` | all paths |
| `@app.use` / `@app.use("/api/*")` | decorator forms |
| `app.route("/v1", sub)` | mounts a sub-app; its middleware is re-scoped under `/v1` |

- Patterns are only `None`, `"*"`, an exact path, or `"<prefix>/*"`. No other wildcards.
- Middleware runs in registration order, as an onion: code before `next()` runs top-down, code after `next()` bottom-up. Registration order relative to routes does not matter.
- Middleware also runs for unmatched paths (404) whose path matches the pattern, so CORS preflights to paths with no `OPTIONS` route are answered.
- A middleware returns `next()`'s result, its own response (short-circuit), or `None` after calling `next()`. Returning `None` without calling `next()` raises `RuntimeError` (500).
- An `HTTPException` raised below propagates up through `next()`; middleware may catch it. Headers added to `c` before the exception are still sent with the error response. Uncaught non-HTTP exceptions go to `app.onError`.
- Recommended order:

```python
import os
from hayabusa import Hayabusa
from hayabusa import middleware as mw

os.environ.setdefault("SECRET_KEY", "change-me-change-me-change-me-32b")
app = Hayabusa()
app.use(mw.secure_headers())                                   # first: headers also on errors from later middleware
app.use(mw.csrf())                                             # before anything that changes state
app.use(mw.session(os.environ["SECRET_KEY"], secure=True))
app.use("/api/*", mw.cors(origins=["https://app.example.com"]))
```

### secure_headers(hsts=True, frame="DENY", referrer="strict-origin-when-cross-origin", csp=None)

Adds headers before calling `next()`, so they are on every response, including `HTTPException` errors raised later.

| Header | Value | Argument |
|---|---|---|
| `X-Content-Type-Options` | `nosniff` | always |
| `X-Frame-Options` | `frame` (`"DENY"`, `"SAMEORIGIN"`) | always sent; `None` sends the literal text `None` |
| `Referrer-Policy` | `referrer` | always sent |
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` | only if `hsts` truthy |
| `Content-Security-Policy` | `csp` | only if `csp` truthy |

HSTS makes browsers refuse plain HTTP for the domain and all subdomains for a year: pass `hsts=False` unless everything is HTTPS-only. Headers are appended, not replaced: a handler setting the same header produces a duplicate.

### csrf(origins=())

Rejects cross-site state-changing requests with `HTTPException(403, "cross-site request blocked")` (text/plain). There are no CSRF tokens: nothing to put in forms or templates, nothing set on `c`.

For methods other than `GET`, `HEAD`, `OPTIONS`, `QUERY`, in this order:
1. `Origin` header is in `origins`: pass.
2. `Sec-Fetch-Site` present: pass only if `same-origin` or `none`. `same-site` (a sibling subdomain) and `cross-site` are blocked.
3. Else `Origin` present: pass only if its host[:port] equals the `Host` header (case-insensitive).
4. Neither header (curl, server-to-server): pass.

- `origins`: list/tuple of full origins allowed to post, e.g. `["https://admin.example.com"]`. Compared exactly with the `Origin` header.
- Behind a proxy, forward the original `Host`, or same-origin posts without `Sec-Fetch-Site` fail.
- `GET`/`HEAD`/`OPTIONS`/`QUERY` handlers must not change state.
- A cross-origin browser app calling your API with cookies needs both `cors(origins=[X], credentials=True)` and `csrf(origins=[X])`.

### session(secret, cookie="session", max_age=14*86400, secure=False, same_site="Lax")

Per-visitor `dict` stored in a signed cookie (HMAC-SHA256, no server storage).

| Argument | Meaning |
|---|---|
| `secret` | `str` (UTF-8 encoded) or `bytes`, at least 32 bytes, else `ValueError("session secret must be at least 32 bytes")` at factory time. Same on all workers/servers. Changing it signs everyone out. Generate: `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `cookie` | cookie name |
| `max_age` | seconds. Cookie `Max-Age`, and the signature is rejected when older than this. Counted from the last change: an unchanged session is not re-signed, so it expires `max_age` after the last write even if used daily. |
| `secure` | `True`: cookie only over HTTPS (set in production) |
| `same_site` | `SameSite` value (`"Lax"`, `"Strict"`, `"None"`); falsy omits it |

Behaviour per request:
- Before `next()`: reads the cookie, verifies it; a missing, tampered, expired or non-dict value gives `{}`. Sets `c.set("session", data)`.
- Handlers read and write `c.get("session")` as a dict (in place; nested mutation is detected).
- After `next()` returns: if the dict is empty and a cookie was sent, the cookie is deleted (`session=; Max-Age=0`). If its JSON differs from before, a new cookie is set: `session=<token>; Path=/; Max-Age=<max_age>; [Secure;] HttpOnly; SameSite=<same_site>`. Otherwise no `Set-Cookie`.
- If the handler or a later middleware raises (including `HTTPException`), changes made before that are still written.
- The cookie is signed with a key derived from `secret` and the cookie name: a `sign(secret, ...)` token is not accepted as a session, and `unsign(secret, cookie)` returns `None`.
- Data is JSON: values must be JSON-serializable (a `datetime` gives `TypeError`, a 500), tuples come back as lists, non-string keys as strings.
- The visitor can read (base64 JSON) but not change it. Store ids and flags, never secrets. Keep it under ~3 KB.
- No per-session revocation. To sign a user out everywhere, store a version number on the user and compare it on each request.
- Without the middleware, `c.get("session")` is `None`.
- Templates do not see the session automatically: `c.render("x.html", session=c.get("session"))`.

```python
from hayabusa import Hayabusa, HTTPException
from hayabusa import middleware as mw
from hayabusa.templates import template

app = Hayabusa()
app.use(mw.session("s" * 32))
greet = template("{% if session.get('uid') %}Hi user {{ session['uid'] }}{% else %}Please log in{% end %}")

@app.post("/login")
def login(c):
    form = c.req.parseBody()
    if form.get("password") != "pw":
        raise HTTPException(401, "wrong password")
    c.get("session")["uid"] = 7
    return c.redirect("/", 303)

@app.get("/")
def home(c):
    return c.html(greet(session=c.get("session")))

@app.post("/logout")
def logout(c):
    c.get("session").clear()          # empty dict -> cookie deleted
    return c.redirect("/", 303)

F = {"Content-Type": "application/x-www-form-urlencoded"}
_, h, _ = app.request("/login", method="POST", headers=F, body="password=pw")
cookie = h["set-cookie"].split(";")[0]
print(app.request("/", headers={"Cookie": cookie})[2])          # b'Hi user 7'
print(app.request("/logout", method="POST", headers={"Cookie": cookie})[1]["set-cookie"])
# session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax
```

### sign(secret, obj) / unsign(secret, token, max_age=None)

Signed tokens for other uses (password reset links, email confirmation). Put the purpose in `obj` and check it: tokens signed with one secret are otherwise interchangeable.

- `sign(secret, obj) -> str`: `"<base64url JSON>.<hex unix time>.<base64url HMAC-SHA256>"`. `obj` must be JSON-serializable. `secret` must be `bytes` (a `str` raises `TypeError: key: expected bytes or bytearray, but got 'str'`); no length check.
- `unsign(secret, token, max_age=None) -> obj | None`: `None` if the signature is wrong, the token is malformed or not a string, or it is older than `max_age` seconds. Never raises for bad tokens.

```python
from hayabusa import middleware as mw
key = b"k" * 32
t = mw.sign(key, {"uid": 1, "purpose": "reset"})
print(mw.unsign(key, t, max_age=3600))   # {'uid': 1, 'purpose': 'reset'}
print(mw.unsign(b"j" * 32, t))           # None
print(mw.unsign(key, "garbage"))         # None
```

### cors(origins="*", methods="GET, POST, PUT, PATCH, DELETE, OPTIONS, QUERY", headers=None, credentials=False, max_age=600)

| Argument | Meaning |
|---|---|
| `origins` | `"*"` or a list of exact origins (`"https://app.example.com"`, scheme and port included) |
| `methods` | `Access-Control-Allow-Methods` value on preflight |
| `headers` | `Access-Control-Allow-Headers` on preflight; `None` echoes the request's `Access-Control-Request-Headers`, or `*` if absent |
| `credentials` | `True` adds `Access-Control-Allow-Credentials: true`. With `origins="*"` the factory raises `ValueError("cors(credentials=True) needs an explicit list of origins")`. |
| `max_age` | `Access-Control-Max-Age` seconds on preflight |

Behaviour:
- No `Origin` header, or origin not allowed: no `Access-Control-*` headers, `next()` runs normally (the request is not blocked server-side; the browser hides the response).
- Allowed: `Access-Control-Allow-Origin` = `*` (for `origins="*"`) or the request origin; plus `Access-Control-Allow-Credentials: true` if `credentials`. Set before `next()`, so error responses carry them too.
- With a list of origins every response, allowed or not, carries `Vary: Origin`.
- Preflight (`OPTIONS` with `Access-Control-Request-Method`) from an allowed origin: answered by the middleware with `204`, empty body, plus `Allow-Methods`, `Allow-Headers`, `Max-Age`. The handler does not run; no route is needed.
- CORS limits what pages can read. It does not stop the request. Protect state changes with `csrf()`.

```python
from hayabusa import Hayabusa
from hayabusa import middleware as mw

app = Hayabusa()
app.use("/api/*", mw.cors(origins=["https://app.example.com"], credentials=True))
app.get("/api/data", lambda c: c.json([1]))

h = app.request("/api/data", headers={"Origin": "https://app.example.com"})[1]
print(h["access-control-allow-origin"], h["vary"], h["access-control-allow-credentials"])
# https://app.example.com Origin true
s, h, _ = app.request("/api/data", method="OPTIONS", headers={
    "Origin": "https://app.example.com", "Access-Control-Request-Method": "POST",
    "Access-Control-Request-Headers": "content-type"})
print(s, h["access-control-allow-methods"], h["access-control-allow-headers"], h["access-control-max-age"])
# 204 GET, POST, PUT, PATCH, DELETE, OPTIONS, QUERY content-type 600
print("access-control-allow-origin" in app.request("/api/data", headers={"Origin": "https://evil.com"})[1])  # False
```

### Writing your own

```python
import time
from hayabusa import Hayabusa, HTTPException

def timing():
    def middleware(c, next):
        t = time.perf_counter()
        res = next()                                   # run the rest of the chain
        c.header("Server-Timing", "app;dur=%.1f" % ((time.perf_counter() - t) * 1000))
        return res
    return middleware

def require_key(key):
    def middleware(c, next):
        if c.req.header("x-api-key") != key:
            raise HTTPException(401, "bad key")        # short-circuit
        c.set("client", "trusted")                     # read in handlers with c.get("client")
        return next()
    return middleware

app = Hayabusa()
app.use(timing())
app.use("/api/*", require_key("k1"))
app.get("/api/me", lambda c: c.text(c.get("client")))
print(app.request("/api/me")[0], app.request("/api/me", headers={"X-API-Key": "k1"})[2])   # 401 b'trusted'
```

`c.set(key, value)` / `c.get(key, default=None)` / `c.var` (dict) share per-request values between middleware and handlers. `c.header(name, value)` works before or after `next()`.

### Pitfalls (middleware)

- `cors(origins=...)` and `csrf(origins=...)` must be lists/tuples. A plain string is matched by substring (`"https://app" in "https://app.example.com"` is true), allowing unintended origins.
- `origins=["*"]` is not a wildcard; it matches only the literal origin `*`.
- Session values must be JSON-serializable; tuples and non-str keys do not round-trip.
- Session expiry is not sliding: it counts from the last change.
- `sign`/`unsign` need a `bytes` secret, while `session` also accepts `str`.
- `csrf()` blocks `Sec-Fetch-Site: same-site`, so a sibling subdomain posting needs `origins=[...]`.
- `secure_headers` cannot omit `X-Frame-Options` or `Referrer-Policy` (`None` sends the text `None`).
- Register `secure_headers` first; middleware registered before it short-circuiting with its own response (e.g. a CORS preflight) will not carry its headers.
- A middleware returning `None` without calling `next()` gives a 500 `RuntimeError`.
