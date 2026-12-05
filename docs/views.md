# Views: server rendering and single-page apps in Python

`hayabusa.view` lets you write UI components once, in Python, and have them:

1. rendered to HTML on the server for every first request, and
2. run again in the browser (through [Pyodide](https://pyodide.org), Python compiled to WebAssembly), where they take over the page: clicks update state, and links switch pages without a full reload.

It plays the role Next.js plays for React. It is optional: ordinary sites use [templates](templates.md).

## Two files

Components go in a module that both the server and the browser load. It may import only `hayabusa.view` and other browser-safe modules.

```python
# ui.py: runs on the server AND in the browser
from hayabusa.view import App, Link, el, h, use_state


def Layout(children, path):
    return el.div(el.nav(Link("Home", href="/"), " ", Link("Items", href="/items")), el.main(children))


ui = App(layout=Layout)


def Counter(start=0):
    n, set_n = use_state(start)
    return el.button(f"clicked {n}", on_click=lambda e: set_n(n + 1))


@ui.page("/", title="Home")
def Home(data, params):
    return el.div(el.h1("Welcome"), h(Counter, {"start": 0}))


@ui.page("/items/:id", title=lambda data: data["name"])
def Item(data, params):
    return el.div(el.h1(data["name"]), el.p(f"price {data['price']}"), Link("back", href="/"))
```

Data loading stays in server code, so database imports and secrets never reach the browser:

```python
# app.py: server only
from hayabusa import Hayabusa, view

from models import Product
from ui import ui

app = Hayabusa()


@ui.loader("/items/:id")
def load_item(params, query):
    p = Product.objects.get(id=int(params["id"]))
    return {"name": p.name, "price": str(p.price)}        # must be JSON-serializable; it is sent to the browser


view.mount(app, ui, "ui")                                  # "ui" is the module name the browser will import

if __name__ == "__main__":
    app.listen()
```

Register loaders before `view.mount()`. A page with a loader is served as a [`@threaded`](concurrency.md) handler, so the loader may block on the database.

Everything a loader returns is embedded in the page and visible to the visitor. Return only what the page may show.

`examples/ssr/` is a complete demo.

## Elements and components

`el.<tag>(*children, **props)` builds an element. Because `class` is a Python keyword, write `class_`. Event handlers are `on_click`, `on_input` and so on.

```python
el.a("Docs", href="/docs", class_="button")
el.input(value=text, on_input=lambda e: set_text(e.target.value))
el.ul([el.li(item.name, key=item.id) for item in items])
```

A component is a function that returns elements. Use it with `h(Component, {"prop": value})`. Give list items a `key` so they keep their state when the list is reordered.

Strings are escaped when rendered, on the server and in the browser.

## State

Hooks work as in React and must be called in the same order on every render.

| Hook | Purpose |
|---|---|
| `use_state(initial)` | `(value, set_value)`; setting re-renders the component |
| `use_effect(fn, deps)` | run `fn` after render when `deps` change; `fn` may return a cleanup function; browser only |
| `use_memo(fn, deps)` | cache a computed value |
| `use_ref(initial)` | a mutable box with `.current` that survives renders |
| `use_signal(initial)` | a `Signal` owned by the component |
| `use_router()` | `.path`, `.params`, `.navigate(url)` |

For state shared between components, use signals. A component that reads a signal re-renders when it changes.

```python
from hayabusa.view import Signal, computed

cart = Signal([])
total = computed(lambda: sum(item["price"] for item in cart.value))

def CartBadge():
    return el.span(f"{len(cart.value)} items, {total.value}")
```

A module-level signal is shared by every request on the server. Use module-level signals only for browser state, and set them in event handlers or effects, never during server rendering.

## Pages, caching and navigation

| Page option | Effect |
|---|---|
| `title="..."` or `title=lambda data: ...` | the document title |
| `revalidate=N` | cache the rendered page per worker for N seconds |
| `prerender=False` | render on every request even when the page could be cached |

A page with no loader and no path parameters is rendered once per worker and then served from memory.

`Link("text", href="/path")` renders a normal `<a>`. In the browser it fetches only the next page's data (prefetched on hover) and swaps the page in place. Without JavaScript, or before Pyodide has loaded, it is an ordinary link and the server renders the next page.

## Without the browser runtime

```python
view.mount(app, ui, "ui", client=False)
```

Pages are then plain server-rendered HTML with no Pyodide. You keep components and loaders, and give up client-side state and navigation. This is a good fit for content sites.

## Costs and limits

- **Download size.** Pyodide is about 10 MB on a visitor's first page view, loaded from the jsDelivr CDN, and is cached afterwards. The page is readable at once, because it arrives as HTML; it becomes interactive when Pyodide has started. Do not use the browser runtime where the first interaction must be instant on slow connections.
- **Third-party CDN.** Self-host Pyodide and pass `pyodide="https://your.cdn/pyodide.js"` to `mount()` if you cannot depend on jsDelivr.
- **Content-Security-Policy.** Pyodide needs `script-src` to allow its origin and `'wasm-unsafe-eval'`.
- **No SVG elements yet.**
- During server rendering a component receives `children` as HTML strings, not element objects.
- Rendering is serialized per worker; loaders run in parallel.
