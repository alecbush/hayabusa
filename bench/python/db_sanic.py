"""Sanic with bare asyncpg."""
from sanic import Sanic
from sanic.response import json

from common import HOST, PORT, WORKERS, db_many, db_one, db_update

app = Sanic("bench_db")


@app.get("/db/one")
async def one(request):
    return json(await db_one())


@app.get("/db/many")
async def many(request):
    return json(await db_many())


@app.get("/db/update")
async def update(request):
    return json(await db_update())


if __name__ == "__main__":
    app.run(host=HOST, port=PORT, workers=WORKERS, access_log=False, debug=False)
