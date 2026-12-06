"""Hayabusa on PostgreSQL: the ORM (default) or the bare built-in driver (RAW=1). Handlers are @threaded.

THREADS sets the thread pool of each worker (default 8). Every pool thread keeps one database connection.
"""
import logging
import os
from random import randint

from hayabusa import Hayabusa, orm, pg

from common import HOST, N_ITEMS, PG_URL, PORT, WORKERS

app = Hayabusa(threaded=True)

if os.environ.get("RAW") == "1":
    pg.configure(host="127.0.0.1", port=5433, user="postgres", database="postgres", sslmode="disable")
    COLS = ("id", "name", "price")

    def rows(sql, *args):
        return [dict(zip(COLS, r)) for r in pg.conn().query(sql, args)[1]]

    app.get("/db/one", lambda c: c.json(rows("SELECT id, name, price FROM bench_items WHERE id = $1", randint(1, N_ITEMS))[0]))
    app.get("/db/many", lambda c: c.json(rows("SELECT id, name, price FROM bench_items WHERE id >= $1 ORDER BY id LIMIT 20",
                                              randint(1, N_ITEMS - 20))))

    @app.get("/db/update")
    def update(c):
        pg.conn().query("UPDATE bench_items SET price = $1 WHERE id = $2", (randint(1, 1000), randint(1, N_ITEMS)))
        return c.json({"updated": 1})
else:
    orm.connect(PG_URL + "?sslmode=disable")

    class Item(orm.Model):
        __table__ = "bench_items"
        name = orm.Text()
        price = orm.Int()

    app.get("/db/one", lambda c: c.json(Item.objects.get(id=randint(1, N_ITEMS))))
    app.get("/db/many", lambda c: c.json(list(Item.objects.filter(id__gte=randint(1, N_ITEMS - 20)).order_by("id")[:20])))
    app.get("/db/update", lambda c: c.json(
        {"updated": Item.objects.filter(id=randint(1, N_ITEMS)).update(price=randint(1, 1000))}))

if __name__ == "__main__":
    logging.getLogger("hayabusa").setLevel(logging.WARNING)
    app.listen(port=PORT, host=HOST, workers=WORKERS, threads=int(os.environ.get("THREADS", 8)))
