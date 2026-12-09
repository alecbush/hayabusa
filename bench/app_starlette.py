import jinja2
from hayabusa import orm
from hayabusa.db import Database
from common import TEMPLATE, ROWS
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, JSONResponse, HTMLResponse
from starlette.routing import Route
db = Database("postgresql://postgres@127.0.0.1:5433/postgres")
class Item(orm.Model):
    __table__ = "items"
    name = orm.Text(); price = orm.Int()
db.bind([Item])
def items(n): return list(Item.objects.order_by("id")[:n].values())
page = jinja2.Environment(autoescape=True).from_string(TEMPLATE)
# sync driver called inside async handlers: blocks the loop, same as any sync DB call without a threadpool
async def t(r): return PlainTextResponse("Hello, World!")
async def j(r): return JSONResponse({"message": "Hello, World!"})
async def h(r): return HTMLResponse(page.render(title="Items", rows=ROWS))
async def d1(r): return JSONResponse(Item.objects.filter(id=7).values()[0])
async def dm(r): return JSONResponse(items(20))
async def dh(r): return HTMLResponse(page.render(title="Items", rows=items(20)))
app = Starlette(routes=[Route("/text", t), Route("/json", j), Route("/html", h),
                        Route("/db/one", d1), Route("/db/many", dm), Route("/db/html", dh)])
