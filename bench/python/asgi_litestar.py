from litestar import Litestar, MediaType, get

from common import MESSAGE, ROWS, jinja_page

page = jinja_page()


@get("/text", media_type=MediaType.TEXT, sync_to_thread=False)
def text() -> str:
    return "Hello, World!"


@get("/json", sync_to_thread=False)
def json() -> dict:
    return MESSAGE


@get("/html", media_type=MediaType.HTML, sync_to_thread=False)
def html() -> str:
    return page.render(title="Items", rows=ROWS)


app = Litestar([text, json, html], openapi_config=None)
