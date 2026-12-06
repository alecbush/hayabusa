"""Falcon with bare psycopg 3 and its connection pool."""
from random import randint

import falcon
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from common import N_ITEMS, POOL, PG_URL

pool = ConnectionPool(PG_URL + "?sslmode=disable", min_size=POOL, max_size=POOL,
                      kwargs={"autocommit": True, "row_factory": dict_row})


class One:
    def on_get(self, req, resp):
        with pool.connection() as c:
            resp.media = c.execute("SELECT id, name, price FROM bench_items WHERE id = %s", (randint(1, N_ITEMS),)).fetchone()


class Many:
    def on_get(self, req, resp):
        with pool.connection() as c:
            resp.media = c.execute("SELECT id, name, price FROM bench_items WHERE id >= %s ORDER BY id LIMIT 20",
                                   (randint(1, N_ITEMS - 20),)).fetchall()


class Update:
    def on_get(self, req, resp):
        with pool.connection() as c:
            c.execute("UPDATE bench_items SET price = %s WHERE id = %s", (randint(1, 1000), randint(1, N_ITEMS)))
        resp.media = {"updated": 1}


app = falcon.App()
app.add_route("/db/one", One())
app.add_route("/db/many", Many())
app.add_route("/db/update", Update())
