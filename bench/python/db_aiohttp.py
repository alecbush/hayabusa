"""aiohttp with bare asyncpg. Served by: gunicorn db_aiohttp:app -k aiohttp.GunicornUVLoopWebWorker"""
from aiohttp import web

from common import db_many, db_one, db_update


def route(path, query):
    async def handler(request):
        return web.json_response(await query())
    return web.get(path, handler)


app = web.Application()
app.add_routes([route("/db/one", db_one), route("/db/many", db_many), route("/db/update", db_update)])
