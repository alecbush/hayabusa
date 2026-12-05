from blacksheep import Application, get, html, json, text

from common import MESSAGE, ROWS, jinja_page

app = Application()
page = jinja_page()


@get("/text")
async def text_():
    return text("Hello, World!")


@get("/json")
async def json_():
    return json(MESSAGE)


@get("/html")
async def html_():
    return html(page.render(title="Items", rows=ROWS))
