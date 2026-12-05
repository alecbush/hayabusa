import jinja2
from hayabusa import pg
from common import TEMPLATE, ROWS
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, JSONResponse, HTMLResponse
from starlette.routing import Route
pg.configure(port=5433)
class Item(pg.Model):
    name = pg.Text(); price = pg.Int()
page = jinja2.Environment(autoescape=True).from_string(TEMPLATE)
# sync driver called inside async handlers: blocks the loop, same as any sync DB call without a threadpool
async def t(r): return PlainTextResponse("Hello, World!")
async def j(r): return JSONResponse({"message": "Hello, World!"})
async def h(r): return HTMLResponse(page.render(title="Items", rows=ROWS))
async def d1(r): return JSONResponse(Item.get(7).as_dict())
async def dm(r): return JSONResponse([o.as_dict() for o in Item.all(20)])
async def dh(r): return HTMLResponse(page.render(title="Items", rows=[o.as_dict() for o in Item.all(20)]))
app = Starlette(routes=[Route("/text", t), Route("/json", j), Route("/html", h),
                        Route("/db/one", d1), Route("/db/many", dm), Route("/db/html", dh)])
