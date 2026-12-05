from fastapi import FastAPI
from fastapi.responses import HTMLResponse, PlainTextResponse

from common import MESSAGE, ROWS, jinja_page

app = FastAPI()
page = jinja_page()


@app.get("/text", response_class=PlainTextResponse)
async def text():
    return "Hello, World!"


@app.get("/json")
async def json():
    return MESSAGE


@app.get("/html", response_class=HTMLResponse)
async def html():
    return page.render(title="Items", rows=ROWS)
