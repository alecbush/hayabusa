"""REST API on hayabusa.db models: authors and books with relations, filtering and pagination.
    DATABASE_URL=sqlite:///app.db python examples/api/app.py
    DATABASE_URL=postgresql://user:pass@localhost/app python examples/api/app.py
    (mysql://... works too, with PyMySQL installed)
"""
import os
from datetime import date, datetime
from decimal import Decimal

from hayabusa import Hayabusa, HTTPException, schema, threaded
from hayabusa.db import Database, DbError, NotFound, Conflict, Model, ValidationError, col, fn, migrate, ref

db = Database(os.environ.get("DATABASE_URL", "sqlite:///app.db"))


class Author(Model):
    name: str = col(max_length=100)
    email: str = col(max_length=200, unique=True)
    joined: datetime = col(auto_now_add=True)


class Book(Model):
    title: str = col(max_length=200, index=True)
    price: Decimal = col(digits=10, places=2)
    author: Author = ref(backref="books", on_delete="cascade")
    tags: list[str] = []
    published: date | None


db.bind(Author, Book)


class AuthorIn(schema.Schema):       # what a client may send: anything else is ignored, bad values answer 422
    name: str = schema.field(min_length=1, max_length=100)
    email: str = schema.field(max_length=200, pattern=r"[^@\s]+@[^@\s]+")


class BookIn(schema.Schema):
    title: str = schema.field(min_length=1, max_length=200)
    price: Decimal = schema.field(min=0)
    author_id: int
    tags: list[str] = []
    published: date | None = None


class BookOut(schema.Schema):        # what a client gets back
    id: int
    title: str
    price: Decimal
    author_id: int
    tags: list[str]
    published: date | None


app = Hayabusa()


app.get("/healthz", lambda c: c.text("ok"))


@app.get("/readyz")
@threaded
def ready(c):
    try:
        db.sql("SELECT 1 FROM books LIMIT 1").run()
    except DbError:
        return c.text("unavailable", 503)
    return c.text("ready")


@app.onError
def errors(err, c):
    if isinstance(err, ValidationError):
        return c.json({"errors": err.errors}, 422)
    if isinstance(err, NotFound):
        return c.json({"error": "not found"}, 404)
    if isinstance(err, Conflict):
        return c.json({"error": "conflicts with existing data"}, 409)
    raise err


@app.post("/authors")
@threaded
def create_author(c):
    return c.json(Author.create(**AuthorIn.parse(c.req.json()).to_dict()).to_dict(), 201)


@app.get("/authors/:id{[0-9]+}")
@threaded
def get_author(c):
    a = Author.where().include(Author.books).get(int(c.req.param("id")))
    return c.json({**a.to_dict(), "books": [b.to_dict() for b in a.books]})


@app.post("/books")
@threaded
def create_book(c):
    book = Book.create(**BookIn.parse(c.req.json()).to_dict())
    return c.json(BookOut.dump(book), 201)


@app.get("/books")
@threaded
def list_books(c):
    """?q=title words&max_price=20&author=Ann&order=-price&page=2"""
    books = Book.where().include(Book.author)
    if c.req.query("q"):
        books = books.where(Book.title.icontains(c.req.query("q")))
    if c.req.query("max_price"):
        books = books.where(Book.price <= c.req.query("max_price"))
    if c.req.query("author"):
        books = books.where(Book.author.name.iexact(c.req.query("author")))
    order = c.req.query("order") or "title"
    if order.lstrip("-") not in ("title", "price", "published"):
        raise HTTPException(400, "order must be title, price or published")
    page = max(int(c.req.query("page") or 1), 1)
    size = 20
    total = books.count()
    items = books.order(order, Book.id).offset((page - 1) * size).limit(size).all()
    return c.json({"total": total, "page": page,
                   "items": [{**BookOut.dump(b), "author": b.author.name} for b in items]})


@app.patch("/books/:id{[0-9]+}")
@threaded
def update_book(c):
    b = Book.get(int(c.req.param("id")))
    for k, v in BookIn.partial(c.req.json()).items():   # only the fields that were sent
        setattr(b, k, v)
    return c.json(BookOut.dump(b.save()))


@app.delete("/books/:id{[0-9]+}")
@threaded
def delete_book(c):
    if not Book.where(id=int(c.req.param("id"))).delete():
        raise HTTPException(404, "not found")
    return c.newResponse(b"", 204)


@app.get("/stats")
@threaded
def stats(c):
    return c.json(Book.where().select(books=fn.count(), avg_price=fn.avg(Book.price), cheapest=fn.min(Book.price),
                                      authors=fn.count(Book.author, distinct=True)).one())


if __name__ == "__main__":
    if os.environ.get("AUTO_MIGRATE", "1") == "1":
        migrate(db.models)
    app.listen(port=int(os.environ.get("PORT", 3000)))
