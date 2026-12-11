import jinja2
from hayabusa.db import Database, Model
from common import TEMPLATE, ROWS
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, JSONResponse, HTMLResponse
from starlette.routing import Route
db = Database("postgresql://postgres@127.0.0.1:5433/postgres")
class Item(Model):
    __table__ = "items"
    name: str
    price: int
db.bind(Item)
def items(n): return Item.where().order(Item.id).limit(n).select().all()
page = jinja2.Environment(autoescape=True).from_string(TEMPLATE)
# sync driver called inside async handlers: blocks the loop, same as any sync DB call without a threadpool
async def t(r): return PlainTextResponse("Hello, World!")
async def j(r): return JSONResponse({"message": "Hello, World!"})
async def h(r): return HTMLResponse(page.render(title="Items", rows=ROWS))
async def d1(r): return JSONResponse(Item.where(id=7).select().one())
async def dm(r): return JSONResponse(items(20))
async def dh(r): return HTMLResponse(page.render(title="Items", rows=items(20)))
app = Starlette(routes=[Route("/text", t), Route("/json", j), Route("/html", h),
                        Route("/db/one", d1), Route("/db/many", dm), Route("/db/html", dh)])
