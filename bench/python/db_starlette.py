"""Starlette with bare asyncpg."""
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from common import db_many, db_one, db_update


def route(path, query):
    async def handler(request):
        return JSONResponse(await query())
    return Route(path, handler)


app = Starlette(routes=[route("/db/one", db_one), route("/db/many", db_many), route("/db/update", db_update)])
