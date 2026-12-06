"""hayabusa.view tests on a fake DOM. Oracle: after any update, the live DOM must serialize to the same
HTML as a fresh server render of the same state."""
import ast
import asyncio
import json
import random
from html.parser import HTMLParser

from hayabusa import view as fv
from hayabusa.view import Signal, computed, effect, el, flush, h, render_to_string, use_effect, use_state


# ---- fake DOM -------------------------------------------------------------------------------------
class Node:
    parentNode = None

    @property
    def nextSibling(self):
        p = self.parentNode
        if p is None:
            return None
        k = p.kids.index(self) + 1
        return p.kids[k] if k < len(p.kids) else None


class Text(Node):
    nodeType = 3

    def __init__(self, s):
        self.data = s


class Comment(Node):
    nodeType = 8

    def __init__(self, s):
        self.data = s


class Elem(Node):
    nodeType = 1

    def __init__(self, tag):
        self.tagName = tag.upper()
        self.kids = []
        self.attrs = {}
        self.listeners = {}

    @property
    def firstChild(self):
        return self.kids[0] if self.kids else None

    def insertBefore(self, n, ref):
        if n.parentNode is not None:
            n.parentNode.kids.remove(n)
        n.parentNode = self
        self.kids.insert(len(self.kids) if ref is None else self.kids.index(ref), n)
        DOM_OPS[0] += 1
        return n

    def appendChild(self, n):
        return self.insertBefore(n, None)

    def removeChild(self, n):
        self.kids.remove(n)
        n.parentNode = None
        DOM_OPS[0] += 1

    def setAttribute(self, k, v):
        assert type(v) is str
        self.attrs[k] = v

    def removeAttribute(self, k):
        self.attrs.pop(k, None)

    def addEventListener(self, name, fn):
        assert name not in self.listeners, "listener added twice"
        self.listeners[name] = fn

    def removeEventListener(self, name, fn):
        assert self.listeners.pop(name) is fn

    # DOM properties reflected as attributes so serialization sees them
    @property
    def value(self):
        return self.attrs.get("value", "")

    @value.setter
    def value(self, v):
        self.attrs["value"] = str(v)

    @property
    def checked(self):
        return "checked" in self.attrs

    @checked.setter
    def checked(self, v):
        if v:
            self.attrs["checked"] = ""
        else:
            self.attrs.pop("checked", None)

    @property
    def textContent(self):
        return "".join(k.data if k.nodeType == 3 else k.textContent for k in self.kids if k.nodeType != 8)

    def find(self, pred):
        if pred(self):
            return self
        for k in self.kids:
            if k.nodeType == 1:
                r = k.find(pred)
                if r:
                    return r

    def click(self, **kw):
        ev = Event(**kw)
        node = self
        while node is not None and not ev.stopped:  # bubble
            if "click" in getattr(node, "listeners", {}):
                node.listeners["click"](ev)
            node = node.parentNode
        return ev


class Event:
    def __init__(self, **kw):
        self.button = 0
        self.metaKey = self.ctrlKey = self.shiftKey = self.altKey = False
        self.defaultPrevented = self.stopped = False
        self.__dict__.update(kw)

    def preventDefault(self):
        self.defaultPrevented = True


DOM_OPS = [0]


class Doc:
    def __init__(self):
        self.title = ""
        self.body = Elem("body")

    def createElement(self, t):
        return Elem(t)

    def createTextNode(self, s):
        return Text(s)

    def getElementById(self, i):
        return self.body.find(lambda e: e.attrs.get("id") == i)


class _Parser(HTMLParser):
    def __init__(self, root):
        super().__init__(convert_charrefs=True)
        self.stack = [root]

    def handle_starttag(self, tag, attrs):
        e = Elem(tag)
        for k, v in attrs:
            e.attrs[k] = v if v is not None else ""
        self.stack[-1].appendChild(e)
        if tag not in fv._VOID:
            self.stack.append(e)

    def handle_endtag(self, tag):
        if tag not in fv._VOID:
            assert self.stack.pop().tagName.lower() == tag

    def handle_data(self, d):
        last = self.stack[-1].kids[-1] if self.stack[-1].kids else None
        if last is not None and last.nodeType == 3:
            last.data += d
        else:
            self.stack[-1].appendChild(Text(d))

    def handle_comment(self, d):
        self.stack[-1].appendChild(Comment(d))


def parse(html, root=None):
    root = root or Elem("div")
    p = _Parser(root)
    p.feed(html)
    p.close()
    return root


def ser(n):
    if n.nodeType == 3:
        return fv._esc(n.data)
    if n.nodeType == 8:
        return ""
    t = n.tagName.lower()
    a = "".join(f' {k}="{fv._esc(v)}"' for k, v in sorted(n.attrs.items()))
    if t in fv._VOID:
        return f"<{t}{a}>"
    return f"<{t}{a}>" + "".join(ser(k) for k in n.kids) + f"</{t}>"


def norm(html):
    return "".join(ser(k) for k in parse(html).kids)


def live(root):
    return "".join(ser(k) for k in root.kids)


def fresh_dom():
    fv.set_dom(Doc())
    return Elem("div")


def render(v):
    root = fresh_dom()
    fv._mount(v, root, None, 0)
    flush()
    return root


# ---- tests ----------------------------------------------------------------------------------------
def test_ssr_basics():
    v = el.div(el.input(type="text", disabled=True, value='a"b', on_input=lambda e: 0, hidden=False),
               "x < y & z", 3, None, False, [el.br(), "a", "b"], class_="c", data_id=5,
               style={"font_size": "2px", "color": "red"}, aria_label="L")
    s = render_to_string(v)
    assert s == ('<div class="c" data-id="5" style="font-size:2px;color:red" aria-label="L">'
                 '<input type="text" disabled value="a&quot;b">x &lt; y &amp; z3<br>ab</div>'), s


def test_static_cached_and_skipped():
    calls = []

    def C():
        calls.append(1)
        return el.span("s")
    s = fv.static(el.p(h(C)))
    assert render_to_string(el.div(s)) == render_to_string(el.div(s)) == "<div><p><span>s</span></p></div>"
    assert len(calls) == 1


def test_counter_mount_click_and_oracle():
    def Counter(start):
        n, set_n = use_state(start)
        return el.div(el.button(f"n={n}", on_click=lambda e: set_n(n + 1)), el.span("big") if n > 1 else None)
    root = render(h(Counter, {"start": 0}))
    btn = root.find(lambda e: e.tagName == "BUTTON")
    for want in range(1, 4):
        btn.click()
        assert root.find(lambda e: e.tagName == "BUTTON") is btn  # same node, patched in place
        assert live(root) == norm(render_to_string(h(Counter, {"start": want})))


def test_hydration_adopts_server_nodes():
    def App(items):
        sel, set_sel = use_state(None)
        return el.ul([el.li(x, on_click=lambda e, x=x: set_sel(x), class_="on" if sel == x else None, key=x)
                      for x in items])
    html = render_to_string(h(App, {"items": ["a", "b", "c"]}))
    root = parse(html)
    before = list(root.kids[0].kids)
    fv.set_dom(Doc())
    v = h(App, {"items": ["a", "b", "c"]})
    fv._hydrate(v, root.firstChild, root, 0)
    assert root.kids[0].kids == before  # nothing re-created
    before[1].click()
    assert before[1].attrs.get("class") == "on" and root.kids[0].kids == before


def test_hydration_mismatch_repaired():
    root = parse("<div><b>old</b>junk<i>x</i></div>")
    fv.set_dom(Doc())
    fv._hydrate(el.div(el.span("new")), root.firstChild, root, 0)
    assert live(root) == "<div><span>new</span></div>"


def test_keyed_fuzz_against_oracle():
    rnd = random.Random(7)
    items = Signal(list(range(8)))

    def L():
        return el.ul([el.li(f"i{k}", key=k, class_=f"c{k % 3}") for k in items.value])
    root = render(h(L))
    for _ in range(400):
        cur = list(items.peek())
        nodes = {e.textContent: e for e in root.kids[0].kids}
        op = rnd.random()
        if op < 0.3:
            rnd.shuffle(cur)
        elif op < 0.6 and cur:
            cur.pop(rnd.randrange(len(cur)))
        else:
            cur.insert(rnd.randrange(len(cur) + 1), rnd.randrange(40))
            cur = list(dict.fromkeys(cur))
        items.value = cur
        flush()
        assert live(root) == norm(render_to_string(h(L))), cur
        for e in root.kids[0].kids:  # kept keys keep their DOM node
            if e.textContent in nodes:
                assert nodes[e.textContent] is e


def test_ssr_never_subscribes():
    s = Signal(1)

    def C():
        return el.b(str(s.value))
    for _ in range(3):
        render_to_string(h(C))
    assert not s._subs


def test_unchanged_props_skip_subtree():
    renders = []
    tick = Signal(0)

    def Child(label):
        renders.append(label)
        return el.i(label)

    def Parent():
        return el.div(str(tick.value), h(Child, {"label": "fixed"}))
    root = render(h(Parent))
    tick.value = 1
    flush()
    assert renders == ["fixed"] and live(root) == "<div>1<i>fixed</i></div>"


def test_signals_computed_effect():
    a = Signal(2)
    b = computed(lambda: a.value * 10)
    seen = []
    e = effect(lambda: seen.append(b.value))
    a.value = 3
    a.value = 3  # same value: no update
    flush()
    assert seen == [20, 30]
    e.dispose()
    a.value = 4
    flush()
    assert seen == [20, 30] and b.value == 40


def test_use_effect_lifecycle_and_not_in_ssr():
    log = []
    show = Signal(True)

    def Child():
        def eff():
            log.append("mount")
            return lambda: log.append("cleanup")
        use_effect(eff, [])
        return el.b("c")

    def P():
        return el.div(h(Child) if show.value else "none")
    render_to_string(h(P))
    assert log == []
    render(h(P))
    assert log == ["mount"]
    show.value = False
    flush()
    assert log == ["mount", "cleanup"]


def test_listeners_removed_on_unmount():
    show = Signal(True)
    holder = {}

    def P():
        return el.div(el.button("x", on_click=lambda e: 0, ref=holder.setdefault("r", fv._Ref(None)))
                      if show.value else None)
    render(h(P))
    btn = holder["r"].current
    assert "click" in btn.listeners
    show.value = False
    flush()
    assert btn.listeners == {}


def test_import_is_wasm_safe():
    tree = ast.parse(open(fv.__file__).read())
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            mods.add(n.module)
    allowed = {"json", "re", "sys", "asyncio", "time", "importlib", "threading", "urllib.parse", "js", "pyodide.ffi",
               "pyodide.http"}
    assert mods <= allowed, mods - allowed
    top = {a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    assert top <= {"json", "re", "sys"}  # module import never touches anything else


def test_render_from_several_threads():
    import sys
    import threading

    def Cell(n):
        v, _ = use_state(n)
        return el.li(str(v))

    def Rows(tag):
        t, _ = use_state(tag)
        return el.ul([h(Cell, {"n": "%s%d" % (t, i)}) for i in range(20)], class_=t)
    want = {t: render_to_string(h(Rows, {"tag": t})) for t in "ab"}
    wrong = []

    def run(t):
        for _ in range(300):
            try:
                if render_to_string(h(Rows, {"tag": t})) != want[t]:  # the node is built outside the render
                    wrong.append(t)
            except Exception as e:
                wrong.append(repr(e))
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads as often as possible
    try:
        ts = [threading.Thread(target=run, args=(t,)) for t in "abab"]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    finally:
        sys.setswitchinterval(old)
    assert not wrong, wrong[:3]


# ---- server + client navigation -------------------------------------------------------------------
def server():
    import importlib
    import os
    import sys
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples", "ssr")
    if d not in sys.path:
        sys.path.insert(0, d)
    import demo_server
    importlib.reload(demo_server)
    return demo_server


def test_ssr_pages_data_src_and_isr():
    ds = server()
    st, hd, body = ds.app.request("/items")
    s = body.decode()
    assert st == 200 and hd["content-type"].startswith("text/html")
    assert "<title>Items</title>" in s and s.count("<tr>") == 20 and 'href="/items/3"' in s
    st, _, body = ds.app.request("/items/3")
    assert st == 200 and "<title>item3</title>" in body.decode()
    st, _, body = ds.app.request("/_fv/data?p=%2Fitems%2F4")
    assert st == 200 and json.loads(body) == {"path": "/items/4", "title": "item4",
                                              "data": {"id": 4, "name": "item4", "price": 4}}
    assert ds.app.request("/_fv/data?p=%2Fnope")[0] == 404
    assert ds.app.request("/_fv/data?p=http://evil")[0] == 400
    assert ds.app.request("/_fv/src/demo_ui.py")[0] == 200
    assert ds.app.request("/_fv/src/hayabusa.view.py")[2] == open(fv.__file__, "rb").read()
    for bad in ("demo_server.py", "orm.py", "..%2Fdemo_server.py", "hayabusa.view", "hayabusa.server.py"):
        assert ds.app.request("/_fv/src/" + bad)[0] == 404, bad
    n = []
    real = ds.ui.match("/items-isr")[0].loader
    ds.ui.match("/items-isr")[0].loader = lambda p, q: n.append(1) or real(p, q)
    a = ds.app.request("/items-isr")[2]
    b = ds.app.request("/items-isr")[2]
    assert a == b and len(n) == 1  # second hit served from the ISR cache


def test_automatic_static_optimization():
    ui = fv.App()
    calls = []

    @ui.page("/s")
    def S(data, params):
        calls.append(1)
        return el.p("static")

    @ui.page("/d", prerender=False)
    def D(data, params):
        calls.append(2)
        return el.p("dynamic")
    from hayabusa import Hayabusa
    app = fv.mount(Hayabusa(), ui, "hayabusa.view", client=False)
    for _ in range(3):
        assert b"<p>static</p>" in app.request("/s")[2] and b"<p>dynamic</p>" in app.request("/d")[2]
    assert calls.count(1) == 1 and calls.count(2) == 3


def test_embedded_json_cannot_close_script():
    ui = fv.App()

    @ui.page("/x")
    def X(data, params):
        return el.p(data["s"])
    ui.loader("/x")(lambda p, q: {"s": "</script><script>alert(1)</script>&"})
    from hayabusa import Hayabusa
    app = fv.mount(Hayabusa(), ui, "hayabusa.view", client=False)
    s = app.request("/x")[2].decode()
    assert s.count("</script>") == 1 and "alert(1)" in s and "&lt;/script&gt;" in s


def test_client_boot_hydrate_and_spa_navigation():
    ds = server()
    html = ds.app.request("/items")[2].decode()
    doc = Doc()
    parse(html[html.index("<body>") + 6: html.index("</body>")], doc.body)
    pushed, fetched = [], []

    class Win:
        class history:
            pushState = staticmethod(lambda s, t, u: pushed.append(u))
        scrollTo = staticmethod(lambda x, y: None)

    async def fetch_json(url):
        fetched.append(url)
        st, _, b = ds.app.request(url)
        return st, json.loads(b)

    async def go():
        fv.set_dom(doc, Win)
        fv._fetch_json = fetch_json
        fv._cache.clear()
        root = doc.getElementById("__fv")
        table_before = root.find(lambda e: e.tagName == "TABLE")
        fv.boot(ds.ui)
        assert root.find(lambda e: e.tagName == "TABLE") is table_before  # hydrated, not re-rendered
        nav = root.find(lambda e: e.tagName == "NAV")
        link = root.find(lambda e: e.attrs.get("href") == "/items/5")
        link.listeners["mouseenter"](Event())  # prefetch on hover
        ev = link.click()
        assert ev.defaultPrevented
        for _ in range(5):
            await asyncio.sleep(0)
        assert pushed == ["/items/5"] and fetched == ["/_fv/data?p=/items/5"]  # one fetch: prefetch reused
        assert doc.title == "item5"
        assert root.find(lambda e: e.tagName == "NAV") is nav  # static nav untouched
        ssr = ds.app.request("/items/5")[2].decode()
        want = ssr[ssr.index('<div id="__fv">') + 15: ssr.index('</div><script id="__FV"')]
        assert live(root) == norm(want)
        btn = root.find(lambda e: e.tagName == "BUTTON")
        btn.click()
        assert btn.textContent == "clicked 6"
        root.find(lambda e: e.attrs.get("href") == "/items").click(ctrlKey=True)  # new-tab click: browser's job
        await asyncio.sleep(0)
        assert pushed == ["/items/5"]
    asyncio.run(go())


if __name__ == "__main__":
    import sys
    fails = 0
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            try:
                f()
                print("ok  ", name)
            except Exception:
                fails += 1
                import traceback
                print("FAIL", name)
                traceback.print_exc()
    print(f"{fails} failed")
    sys.exit(1 if fails else 0)
