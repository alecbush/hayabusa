from bottle import Bottle, response

from common import MESSAGE, ROWS, jinja_page

app = Bottle()
page = jinja_page()


@app.get("/text")
def text():
    response.content_type = "text/plain"
    return "Hello, World!"


@app.get("/json")
def json():
    return MESSAGE


@app.get("/html")
def html():
    return page.render(title="Items", rows=ROWS)
