from sanic import Sanic
from sanic.response import html, json, text

from common import HOST, MESSAGE, PORT, ROWS, WORKERS, jinja_page

app = Sanic("bench")
page = jinja_page()


@app.get("/text")
async def text_(request):
    return text("Hello, World!")


@app.get("/json")
async def json_(request):
    return json(MESSAGE)


@app.get("/html")
async def html_(request):
    return html(page.render(title="Items", rows=ROWS))


if __name__ == "__main__":
    app.run(host=HOST, port=PORT, workers=WORKERS, access_log=False, debug=False)
