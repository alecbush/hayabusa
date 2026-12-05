from flask import Flask

from common import MESSAGE, ROWS, jinja_page

app = Flask(__name__)
page = jinja_page()


@app.get("/text")
def text():
    return "Hello, World!", 200, {"Content-Type": "text/plain"}


@app.get("/json")
def json():
    return MESSAGE


@app.get("/html")
def html():
    return page.render(title="Items", rows=ROWS)
