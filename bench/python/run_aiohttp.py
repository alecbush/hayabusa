"""served by: gunicorn run_aiohttp:app -k aiohttp.GunicornUVLoopWebWorker"""
from aiohttp import web

from common import MESSAGE, ROWS, jinja_page

page = jinja_page()


async def text(request):
    return web.Response(text="Hello, World!")


async def json(request):
    return web.json_response(MESSAGE)


async def html(request):
    return web.Response(text=page.render(title="Items", rows=ROWS), content_type="text/html")


app = web.Application()
app.add_routes([web.get("/text", text), web.get("/json", json), web.get("/html", html)])
