import falcon

from common import MESSAGE, ROWS, jinja_page

page = jinja_page()


class Text:
    def on_get(self, req, resp):
        resp.content_type = falcon.MEDIA_TEXT
        resp.text = "Hello, World!"


class Json:
    def on_get(self, req, resp):
        resp.media = MESSAGE


class Html:
    def on_get(self, req, resp):
        resp.content_type = falcon.MEDIA_HTML
        resp.text = page.render(title="Items", rows=ROWS)


app = falcon.App()
app.add_route("/text", Text())
app.add_route("/json", Json())
app.add_route("/html", Html())
