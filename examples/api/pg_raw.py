"""The bare Postgres driver (hayabusa.pg) without the ORM: a small CRUD API for items.
    PGHOST=127.0.0.1 PGPORT=5432 PGUSER=postgres PGPASSWORD=secret python examples/api/pg_raw.py
"""
import os

from hayabusa import Hayabusa, HTTPException, pg
from hayabusa.pg import Int, Model, Text, transaction

pg.configure(
    host=os.environ.get("PGHOST", "127.0.0.1"),
    port=int(os.environ.get("PGPORT", 5432)),
    user=os.environ.get("PGUSER", "postgres"),
    password=os.environ.get("PGPASSWORD"),
    database=os.environ.get("PGDATABASE", "postgres"),
    sslmode=os.environ.get("PGSSLMODE", "disable"),   # "require" or "verify-full" over a network
)


class Item(Model):          # table "items" with a serial "id" column
    name = Text()
    price = Int()


def setup():
    db = pg.conn()
    db.query("create table if not exists items (id serial primary key, name text not null, price int not null)")


app = Hayabusa(threaded=True)   # every handler queries the database: run them on the thread pool


def clean(x):
    """validate one item from untrusted JSON -> dict with only the allowed columns"""
    if not isinstance(x, dict) or not isinstance(x.get("name"), str) or not isinstance(x.get("price"), int):
        raise HTTPException(422, 'expected {"name": str, "price": int}')
    return {"name": x["name"], "price": x["price"]}


@app.get("/items")
def list_items(c):
    limit = min(int(c.req.query("limit") or 20), 100)
    return c.json([i.as_dict() for i in Item.all(limit)])


@app.get("/items/:id{[0-9]+}")
def get_item(c):
    item = Item.get(int(c.req.param("id")))
    if item is None:
        raise HTTPException(404, "item not found")
    return c.json(item.as_dict())


@app.post("/items")
def create_item(c):
    return c.json(Item.create(**clean(c.req.json())).as_dict(), 201)


@app.put("/items/:id{[0-9]+}")
def update_item(c):
    item = Item.get(int(c.req.param("id")))
    if item is None:
        raise HTTPException(404, "item not found")
    for k, v in clean(c.req.json()).items():
        setattr(item, k, v)
    item.save()
    return c.json(item.as_dict())


@app.delete("/items/:id{[0-9]+}")
def delete_item(c):
    names, rows = pg.conn().query("delete from items where id = $1 returning id", (int(c.req.param("id")),))
    if not rows:
        raise HTTPException(404, "item not found")
    return c.newResponse(b"", 204)


@app.get("/items/search")
def search(c):
    # raw SQL with parameters ($1, $2): values are never pasted into the SQL text
    names, rows = pg.conn().query(
        "select id, name, price from items where name ilike $1 and price <= $2 order by price limit 50",
        ("%" + (c.req.query("q") or "") + "%", int(c.req.query("max_price") or 1_000_000)))
    return c.json([dict(zip(names, r)) for r in rows])


@app.post("/items/bulk")
def bulk(c):
    items = c.req.json()
    if not isinstance(items, list):
        raise HTTPException(422, "expected a list")
    with transaction():               # all inserted, or none if any fails
        created = [Item.create(**clean(x)).id for x in items]
    return c.json({"created": created}, 201)


if __name__ == "__main__":
    setup()
    app.listen(port=int(os.environ.get("PORT", 3000)))
