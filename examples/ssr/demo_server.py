"""hayabusa.view demo (SSR + SPA): python examples/ssr/demo_server.py, then open http://localhost:3000/"""
import os

from hayabusa import Hayabusa, view

from demo_ui import ui

ROWS = [{"id": i, "name": f"item{i}", "price": i} for i in range(1, 21)]
app = Hayabusa()


@ui.loader("/items")
def items(params, query):
    return {"title": "Items", "rows": ROWS}


ui.loader("/items-isr")(items)


@ui.loader("/items/:id")
def item(params, query):
    i = int(params["id"])
    return next(r for r in ROWS if r["id"] == i) if 1 <= i <= len(ROWS) else {"name": "missing", "price": 0}


view.mount(app, ui, "demo_ui", client=os.environ.get("CLIENT", "1") == "1",
           pyodide=os.environ.get("PYODIDE_URL", view.PYODIDE))  # PYODIDE_URL: a self-hosted pyodide.js
app.get("/text", lambda c: c.text("Hello, World!"))

if __name__ == "__main__":
    app.listen(port=int(os.environ.get("PORT", 3000)), workers=int(os.environ.get("WORKERS", 2)))
