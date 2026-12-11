"""Hayabusa on PostgreSQL: models (default) or native SQL through db.sql() (RAW=1). Handlers are @threaded.

THREADS sets the thread pool of each worker (default 8). Every pool thread keeps one database connection.
"""
import logging
import os
from random import randint

from hayabusa import Hayabusa
from hayabusa.db import Database, Model

from common import HOST, N_ITEMS, PG_URL, PORT, WORKERS

app = Hayabusa(threaded=True)
db = Database(PG_URL + "?sslmode=disable")

if os.environ.get("RAW") == "1":
    app.get("/db/one", lambda c: c.json(db.sql("SELECT id, name, price FROM bench_items WHERE id = :id",
                                                     id=randint(1, N_ITEMS)).first()))
    app.get("/db/many", lambda c: c.json(db.sql("SELECT id, name, price FROM bench_items WHERE id >= :id ORDER BY id LIMIT 20",
                                                  id=randint(1, N_ITEMS - 20)).all()))

    @app.get("/db/update")
    def update(c):
        db.sql("UPDATE bench_items SET price = :p WHERE id = :id", p=randint(1, 1000), id=randint(1, N_ITEMS)).run()
        return c.json({"updated": 1})
else:
    class Item(Model):
        __table__ = "bench_items"
        name: str
        price: int
    db.bind(Item)

    app.get("/db/one", lambda c: c.json(Item.get(randint(1, N_ITEMS))))
    app.get("/db/many", lambda c: c.json(Item.where(Item.id >= randint(1, N_ITEMS - 20)).order(Item.id).limit(20).all()))
    app.get("/db/update", lambda c: c.json(
        {"updated": Item.where(id=randint(1, N_ITEMS)).update(price=randint(1, 1000))}))

if __name__ == "__main__":
    logging.getLogger("hayabusa").setLevel(logging.WARNING)
    app.listen(port=PORT, host=HOST, workers=WORKERS, threads=int(os.environ.get("THREADS", 8)))
