"""Shared UI for the hayabusa.view demo: runs on the server (SSR) and in the browser (Pyodide).
Import nothing server-only here; data comes from loaders registered in demo_server.py."""
from hayabusa.view import App, Link, el, h, static, use_state

NAV = static(el.nav(Link("Home", href="/"), " | ", Link("Items", href="/items"),
                    " | ", Link("Items (ISR)", href="/items-isr")))


def Layout(children, path):
    return el.div(NAV, el.main(children), class_="app")


ui = App(layout=Layout)


def Counter(start=0):
    n, set_n = use_state(start)
    return el.button(f"clicked {n}", on_click=lambda e: set_n(n + 1))


def Row(r):
    return el.tr(el.td(r["id"]), el.td(Link(r["name"], href=f"/items/{r['id']}")), el.td(r["price"]))


def ItemTable(data, params):
    return el.div(el.h1(data["title"]),
                  el.table([h(Row, {"r": r, "key": r["id"]}) for r in data["rows"]]))


@ui.page("/", title="Home")
def Home(data, params):
    return el.div(el.h1("hayabusa.view"), el.p("Server-rendered, then a single-page app."), h(Counter, {"start": 0}))


ui.page("/items", title="Items")(ItemTable)
ui.page("/items-isr", title="Items", revalidate=1)(ItemTable)


@ui.page("/items/:id", title=lambda d: d["name"])
def Item(data, params):
    return el.div(el.h1(data["name"]), el.p(f"price {data['price']}"), h(Counter, {"start": data["price"]}),
                  Link("back", href="/items"))
