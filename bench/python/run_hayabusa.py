import logging
import os

from hayabusa import Hayabusa
from hayabusa.templates import template

from common import HOST, MESSAGE, PORT, ROWS, TEMPLATE, WORKERS

page = template(TEMPLATE)
app = Hayabusa(threaded=os.environ.get("THREADED") == "1")
app.get("/text", lambda c: c.text("Hello, World!"))
app.get("/json", lambda c: c.json(MESSAGE))
app.get("/html", lambda c: c.html(page(title="Items", rows=ROWS)))

if __name__ == "__main__":
    logging.getLogger("hayabusa").setLevel(logging.WARNING)
    app.listen(port=PORT, host=HOST, workers=WORKERS)
