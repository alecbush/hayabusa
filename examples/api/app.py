"""REST API on the ORM: authors and books with relations, filtering and pagination.
    DATABASE_URL=sqlite:///app.db python examples/api/app.py
    DATABASE_URL=postgresql://user:pass@localhost/app python examples/api/app.py
    (mysql://..., mssql://..., oracle://... work too with their drivers installed)
"""
import os

from hayabusa import Hayabusa, HTTPException, orm

orm.connect(os.environ.get("DATABASE_URL", "sqlite:///app.db"))


class Author(orm.Model):
    name = orm.Text(max_length=100)
    email = orm.Text(max_length=200, unique=True)
    joined = orm.DateTime(auto_now_add=True)


class Book(orm.Model):
    title = orm.Text(max_length=200, index=True)
    price = orm.Decimal(10, 2)
    author = orm.ForeignKey(Author, related_name="books", on_delete="CASCADE")
    tags = orm.JSON(default=list)
    published = orm.Date(null=True)


app = Hayabusa(threaded=True)   # every handler queries the database: run them on the thread pool


@app.onError
def errors(err, c):
    if isinstance(err, orm.ValidationError):
        return c.json({"errors": err.errors}, 422)
    if isinstance(err, orm.DoesNotExist):
        return c.json({"error": "not found"}, 404)
    if isinstance(err, orm.IntegrityError):
        return c.json({"error": "conflicts with existing data"}, 409)
    raise err


def json_body(c, *allowed):
    data = c.req.json()
    if not isinstance(data, dict):
        raise HTTPException(422, "expected a JSON object")
    return {k: data[k] for k in allowed if k in data}  # only whitelisted fields reach the model


@app.post("/authors")
def create_author(c):
    return c.json(Author.objects.create(**json_body(c, "name", "email")).to_dict(), 201)


@app.get("/authors/:id{[0-9]+}")
def get_author(c):
    a = Author.objects.prefetch_related("books").get(id=int(c.req.param("id")))
    return c.json({**a.to_dict(), "books": [b.to_dict() for b in a.books]})


@app.post("/books")
def create_book(c):
    data = json_body(c, "title", "price", "author_id", "tags", "published")
    if "published" in data and data["published"] is not None:
        import datetime
        data["published"] = datetime.date.fromisoformat(data["published"])
    return c.json(Book.objects.create(**data).to_dict(), 201)


@app.get("/books")
def list_books(c):
    """?q=title words&max_price=20&author=Ann&order=-price&page=2"""
    qs = Book.objects.select_related("author")
    if c.req.query("q"):
        qs = qs.filter(title__icontains=c.req.query("q"))
    if c.req.query("max_price"):
        qs = qs.filter(price__lte=c.req.query("max_price"))
    if c.req.query("author"):
        qs = qs.filter(author__name__iexact=c.req.query("author"))
    order = c.req.query("order") or "title"
    if order.lstrip("-") not in ("title", "price", "published"):
        raise HTTPException(400, "order must be title, price or published")
    page = max(int(c.req.query("page") or 1), 1)
    size = 20
    total = qs.count()
    items = qs.order_by(order, "id")[(page - 1) * size: page * size]
    return c.json({"total": total, "page": page,
                   "items": [{**b.to_dict(), "author": b.author.name} for b in items]})


@app.patch("/books/:id{[0-9]+}")
def update_book(c):
    b = Book.objects.get(id=int(c.req.param("id")))
    for k, v in json_body(c, "title", "price", "tags").items():
        setattr(b, k, v)
    return c.json(b.save().to_dict())


@app.delete("/books/:id{[0-9]+}")
def delete_book(c):
    if not Book.objects.filter(id=int(c.req.param("id"))).delete():
        raise HTTPException(404, "not found")
    return c.newResponse(b"", 204)


@app.get("/stats")
def stats(c):
    return c.json(Book.objects.aggregate(books=orm.Count("id"), avg_price=orm.Avg("price"),
                                         cheapest=orm.Min("price"), authors=orm.Count("author", distinct=True)))


if __name__ == "__main__":
    orm.migrate([Author, Book])   # creates tables / adds new columns; never drops anything
    app.listen(port=int(os.environ.get("PORT", 3000)))
