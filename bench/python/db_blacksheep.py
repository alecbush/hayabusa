"""BlackSheep with bare asyncpg."""
from blacksheep import Application, get, json

from common import db_many, db_one, db_update

app = Application()


@get("/db/one")
async def one():
    return json(await db_one())


@get("/db/many")
async def many():
    return json(await db_many())


@get("/db/update")
async def update():
    return json(await db_update())
