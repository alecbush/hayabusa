from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

from common import MESSAGE, ROWS, jinja_page

page = jinja_page()


async def text(request):
    return PlainTextResponse("Hello, World!")


async def json(request):
    return JSONResponse(MESSAGE)


async def html(request):
    return HTMLResponse(page.render(title="Items", rows=ROWS))


app = Starlette(routes=[Route("/text", text), Route("/json", json), Route("/html", html)])
