"""Hayabusa on PostgreSQL: the ORM (default) or raw SQL through db.query() and db.execute() (RAW=1). Handlers are @threaded.

THREADS sets the thread pool of each worker (default 8). Every pool thread keeps one database connection.
"""
import logging
import os
from random import randint

from hayabusa import Hayabusa, orm
from hayabusa.db import Database

from common import HOST, N_ITEMS, PG_URL, PORT, WORKERS

app = Hayabusa(threaded=True)
db = Database(PG_URL + "?sslmode=disable")

if os.environ.get("RAW") == "1":
    app.get("/db/one", lambda c: c.json(db.query_one("SELECT id, name, price FROM bench_items WHERE id = :id",
                                                     id=randint(1, N_ITEMS))))
    app.get("/db/many", lambda c: c.json(db.query("SELECT id, name, price FROM bench_items WHERE id >= :id ORDER BY id LIMIT 20",
                                                  id=randint(1, N_ITEMS - 20))))

    @app.get("/db/update")
    def update(c):
        db.execute("UPDATE bench_items SET price = :p WHERE id = :id", p=randint(1, 1000), id=randint(1, N_ITEMS))
        return c.json({"updated": 1})
else:
    class Item(orm.Model):
        __table__ = "bench_items"
        name = orm.Text()
        price = orm.Int()
    db.bind([Item])

    app.get("/db/one", lambda c: c.json(Item.objects.get(id=randint(1, N_ITEMS))))
    app.get("/db/many", lambda c: c.json(list(Item.objects.filter(id__gte=randint(1, N_ITEMS - 20)).order_by("id")[:20])))
    app.get("/db/update", lambda c: c.json(
        {"updated": Item.objects.filter(id=randint(1, N_ITEMS)).update(price=randint(1, 1000))}))

if __name__ == "__main__":
    logging.getLogger("hayabusa").setLevel(logging.WARNING)
    app.listen(port=PORT, host=HOST, workers=WORKERS, threads=int(os.environ.get("THREADS", 8)))
