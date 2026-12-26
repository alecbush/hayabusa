"""hayabusa.schema: input validation, conversion, error paths, output checks, the 422 answer.
Runs on Linux, macOS and Windows:   python tests/test_schema.py"""
import datetime
import enum
import json
import unittest
import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

from hayabusa import Hayabusa, schema


class Color(enum.Enum):
    RED = "red"
    BLUE = "blue"


class Author(schema.Schema):
    name: str = schema.field(min_length=1, max_length=5)
    email: str | None = None


class Book(schema.Schema):
    title: str
    price: Decimal = schema.field(min=0)
    author: Author
    pages: int = schema.field(1, min=1, max=9999)
    tags: list[Annotated[str, schema.field(max_length=3)]] = []
    published: datetime.date | None = None
    color: Color = Color.RED
    kind: Literal["print", "ebook"] = "print"
    extra: dict[str, int] = schema.field(default=dict)
    code: str = schema.field("AB-1", pattern=r"[A-Z]{2}-\d")


class Node(schema.Schema):
    value: int
    next: "Node | None" = None       # a class that refers to itself


GOOD = {"title": "Go", "price": 12.1, "author": {"name": "Ann"}}


def errors(cls, data):
    try:
        cls.parse(data)
    except schema.ValidationError as e:
        return e.errors
    raise AssertionError("no ValidationError")


class SchemaTests(unittest.TestCase):
    def test_parse_defaults_and_to_dict(self):
        b = Book.parse({**GOOD, "ignored": 1, "published": "2026-01-31", "color": "blue", "tags": ["a"]})
        self.assertEqual((b.title, b.price, b.author.name, b.pages), ("Go", Decimal("12.1"), "Ann", 1))
        self.assertEqual((b.published, b.color), (datetime.date(2026, 1, 31), Color.BLUE))
        self.assertEqual(b.to_dict(), {
            "title": "Go", "price": Decimal("12.1"), "author": {"name": "Ann", "email": None}, "pages": 1,
            "tags": ["a"], "published": datetime.date(2026, 1, 31), "color": "blue", "kind": "print", "extra": {},
            "code": "AB-1"})
        self.assertFalse(hasattr(b, "ignored"))
        Book.parse(GOOD).tags.append("x")              # a mutable default is copied, not shared
        self.assertEqual(Book.parse(GOOD).tags, [])
        self.assertEqual(Author(name="Ann").to_dict(), {"name": "Ann", "email": None})
        self.assertEqual(Node.parse({"value": 1, "next": {"value": "2"}}).next.value, 2)

    def test_text_is_converted_for_query_strings_and_forms(self):
        class Q(schema.Schema):
            page: int
            ratio: float
            deep: bool
            at: datetime.datetime
            t: datetime.time
            id: uuid.UUID
            any: Any
        u = uuid.uuid4()
        q = Q.parse({"page": "2", "ratio": "0.5", "deep": "on", "at": "2026-01-31T10:00:00Z", "t": "10:30",
                     "id": str(u), "any": [1]})
        self.assertEqual((q.page, q.ratio, q.deep, q.t, q.id, q.any), (2, 0.5, True, datetime.time(10, 30), u, [1]))
        self.assertEqual(q.at, datetime.datetime(2026, 1, 31, 10, tzinfo=datetime.timezone.utc))
        self.assertEqual(Q.partial({"ratio": 3})["ratio"], 3.0)

    def test_errors_name_every_bad_field_with_its_path(self):
        self.assertEqual(errors(Book, {
            "price": -1, "author": {"name": "", "email": 5}, "pages": True, "tags": ["ok", "long", 3],
            "published": "soon", "color": "green", "kind": "scroll", "extra": {"a": "x"}, "code": "AB-1\n"}), {
            "title": "is required", "price": "must be at least 0", "author.name": "length must be at least 1",
            "author.email": "must be a string", "pages": "must be an integer",
            "tags.1": "length must be at most 3", "tags.2": "must be a string",
            "published": "must be a date in ISO 8601 format", "color": "must be one of: red, blue",
            "kind": "must be one of: print, ebook", "extra.a": "must be an integer", "code": "has the wrong format"})
        self.assertEqual(errors(Book, {**GOOD, "pages": 10000})["pages"], "must be at most 9999")
        self.assertEqual(errors(Book, {**GOOD, "author": "Ann"}), {"author": "must be an object"})
        self.assertEqual(errors(Book, {**GOOD, "tags": "abc"}), {"tags": "must be a list"})
        self.assertEqual(errors(Book, {**GOOD, "title": None}), {"title": "must be a string"})
        for top in ([GOOD], "title", None, 5):
            self.assertEqual(errors(Book, top), {"": "must be an object"})
        with self.assertRaises(schema.ValidationError):
            Author(name="much too long")

    def test_custom_message(self):
        class Signup(schema.Schema):
            email: str = schema.field(pattern=r"[^@\s]+@[^@\s]+", message="must be an email address")
            age: int = schema.field(18, min=18, message="you must be 18 or older")
            tags: list[Annotated[str, schema.field(max_length=3, message="tag too long")]] = schema.field(
                default=list, max_length=2, message="at most 2 tags")
        self.assertEqual(errors(Signup, {"email": "nope", "age": 17, "tags": ["ok", "long"]}),
                         {"email": "must be an email address", "age": "you must be 18 or older", "tags.1": "tag too long"})
        self.assertEqual(errors(Signup, {"email": 5, "age": "x", "tags": ["a", "b", "c"]}),
                         {"email": "must be an email address", "age": "you must be 18 or older", "tags": "at most 2 tags"})
        self.assertEqual(errors(Signup, {}), {"email": "is required"})   # a missing field keeps its message
        self.assertEqual(Signup.parse({"email": "a@b.c"}).age, 18)

    def test_values_that_are_not_what_they_seem(self):
        class N(schema.Schema):
            i: int = 0
            f: float = 0
            d: Decimal = 0
            b: bool = False
        for bad in ({"i": 1.5}, {"i": "1.5"}, {"i": True}, {"f": "nan"}, {"f": float("inf")}, {"f": 10 ** 400},
                    {"f": True}, {"d": "NaN"}, {"d": "abc"}, {"d": True}, {"b": 1}, {"b": "yes"}):
            self.assertEqual(len(errors(N, bad)), 1, bad)
        self.assertEqual(len(errors(Book, {**GOOD, "tags": [1] * 5000})), schema._MAX_ERRORS)

    def test_partial_checks_only_what_was_sent(self):
        self.assertEqual(Book.partial({"price": "3", "author": {"name": "Bo"}}),
                         {"price": Decimal(3), "author": {"name": "Bo", "email": None}})
        self.assertEqual(Book.partial({}), {})
        with self.assertRaises(schema.ValidationError):
            Book.partial({"price": -1})

    def test_dump_reads_objects_and_keeps_only_declared_fields(self):
        class Row:                                   # stands for an ORM model instance
            name, email, password_hash = "Ann", None, "secret"
        self.assertEqual(Author.dump(Row()), {"name": "Ann", "email": None})
        self.assertEqual(Author.dump({"name": "Ann", "password_hash": "secret"}), {"name": "Ann", "email": None})

        class Shelf(schema.Schema):
            authors: list[Author]
        self.assertEqual(Shelf.dump({"authors": (r for r in [Row()])}), {"authors": [{"name": "Ann", "email": None}]})
        with self.assertRaises(TypeError) as e:      # a wrong response is the app's bug: a 500, never a 422
            Author.dump({"email": 5})
        self.assertNotIsInstance(e.exception, schema.ValidationError)
        self.assertIn("Author: name: is required; email: must be a string", str(e.exception))

    def test_deeply_nested_recursive_schema_is_a_422(self):
        deep = json.loads('{"value": 1, "next": ' * 600 + "null" + "}" * 600)
        for check in (Node.parse, Node.partial):
            with self.assertRaises(schema.ValidationError):  # was a RecursionError: a 500 and a traceback
                check(deep)

    def test_class_definition_errors(self):
        with self.assertRaises(TypeError):
            class A(schema.Schema):
                x: bytes
        with self.assertRaises(TypeError):
            class B(schema.Schema):
                dump: int

    def test_bounds_of_a_time_with_and_without_offset(self):
        utc = datetime.timezone.utc

        class Aware(schema.Schema):
            at: datetime.datetime = schema.field(min=datetime.datetime(2026, 1, 1, tzinfo=utc))

        class Naive(schema.Schema):
            at: datetime.datetime = schema.field(max=datetime.datetime(2026, 1, 1))
        for cls, value, message in ((Aware, "2026-05-01T00:00:00", "must have a UTC offset"),  # was a TypeError, a 500
                                    (Naive, "2025-05-01T00:00:00Z", "must not have a UTC offset")):
            with self.assertRaises(schema.ValidationError) as e:
                cls.parse({"at": value})
            self.assertEqual(e.exception.errors, {"at": message})
        self.assertEqual(Aware.parse({"at": "2026-05-01T00:00:00Z"}).at.month, 5)

    def test_in_an_app(self):
        app = Hayabusa()
        app.post("/authors", lambda c: c.json(Author.parse(c.req.json()), 201))
        app.get("/find", lambda c: c.json(Node.parse(c.req.query())))
        app.get("/leak", lambda c: c.json(Author.dump({"name": 1})))

        def post(body):
            status, headers, out = app.request("/authors", method="POST", body=json.dumps(body))
            return status, headers["content-type"], json.loads(out)
        self.assertEqual(post({"name": "Ann"}), (201, "application/json", {"name": "Ann", "email": None}))
        self.assertEqual(post({"name": 5}), (422, "application/json", {"errors": {"name": "must be a string"}}))
        self.assertEqual(post([]), (422, "application/json", {"errors": {"": "must be an object"}}))
        self.assertEqual(app.request("/find?value=7")[2], b'{"value":7,"next":null}')
        self.assertEqual(app.request("/find?value=x")[0], 422)
        import logging
        logging.getLogger("hayabusa").disabled = True
        try:
            self.assertEqual(app.request("/leak")[0], 500)
        finally:
            logging.getLogger("hayabusa").disabled = False


if __name__ == "__main__":
    unittest.main()
