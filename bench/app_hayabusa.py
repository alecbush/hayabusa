"""Benchmark app for the cross-language comparison (bench_final.sh) and the soak test: plain routes, Postgres routes, an authenticated API."""
import os
import real
from hayabusa import orm, templates as tpl
from common import TEMPLATE, ROWS
from hayabusa import Hayabusa, HTTPException
from hayabusa.db import Database

db = Database("postgresql://postgres@%s:5433/postgres" % os.environ.get("PGHOST", "127.0.0.1"))


class Item(orm.Model):
    __table__ = "items"
    name = orm.Text(); price = orm.Int()


db.bind([Item])


def items(n):
    return list(Item.objects.order_by("id")[:n].values())


page = tpl.template(TEMPLATE)
import jinja2
jpage = jinja2.Environment(autoescape=True).from_string(TEMPLATE)
app = Hayabusa()

app.get("/text", lambda c: c.text("Hello, World!"))
app.get("/json", lambda c: c.json({"message": "Hello, World!"}))
app.get("/html", lambda c: c.html(page(title="Items", rows=ROWS)))
app.get("/html-jinja", lambda c: c.html(jpage.render(title="Items", rows=ROWS)))
app.get("/db/one", lambda c: c.json(Item.objects.get(id=7)))
app.get("/db/many", lambda c: c.json(items(20)))
app.get("/db/html", lambda c: c.html(page(title="Items", rows=items(20))))


@app.use("/api/*")
def auth(c, next):
    uid = real.auth(c.req.header("authorization"))
    if not uid:
        return c.json({"error": "unauthorized"}, 401)
    c.set("uid", uid)
    return next()


@app.get("/api/items")
def list_items(c):
    rows = items(min(int(c.req.query("limit") or 20), 100))
    real.log.info("%s GET /api/items n=%d", c.get("uid"), len(rows))
    return c.json(rows)


@app.post("/api/items")
def add_item(c):
    data, err = real.validate(c.req.json())
    if err:
        return c.json({"error": err}, 422)
    Item.objects.create(**data)
    real.log.info("%s POST /api/items %s", c.get("uid"), data["name"])
    return c.json({"ok": True}, 201)


if __name__ == "__main__":
    import logging
    logging.getLogger("hayabusa").setLevel(logging.WARNING)
    app.listen(port=int(os.environ.get("PORT", 8010)), workers=int(os.environ.get("WORKERS", 2)))
