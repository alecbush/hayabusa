"""run with: python run_robyn.py --processes 2 --workers 1 --log-level WARN"""
from robyn import Response, Robyn

from common import HOST, MESSAGE, PORT, ROWS, jinja_page

app = Robyn(__file__)
page = jinja_page()


@app.get("/text")
def text(request):
    return "Hello, World!"


@app.get("/json")
def json(request):
    return MESSAGE


@app.get("/html")
def html(request):
    return Response(status_code=200, headers={"Content-Type": "text/html; charset=utf-8"},
                    description=page.render(title="Items", rows=ROWS))


if __name__ == "__main__":
    app.start(host=HOST, port=PORT)
