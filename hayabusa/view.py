"""hayabusa.view: components rendered on the server that then run as a single-page app, in pure Python.

One file, standard library only (json, re, sys), no threads, sockets or C extensions, so the same
module runs on the server (CPython) and in the browser (Pyodide / WebAssembly).

    from hayabusa.view import App, el, Link, use_state

    ui = App()

    @ui.page("/users/:id", title=lambda d: d["name"])
    def User(data, params):
        n, set_n = use_state(0)
        return el.div(el.h1(data["name"]), el.button(f"clicked {n}", on_click=lambda e: set_n(n + 1)),
                      Link("home", href="/"))

Server:   view.mount(app, ui, "my_ui_module")   + ui.loader("/users/:id")(fn)
  - every page is server-rendered (SSR), with the loader's data embedded as JSON
  - revalidate=N on a page caches its HTML/data per worker for N seconds (ISR)
Browser: the page boots Pyodide, hydrates the server HTML, and from then on <Link> navigation is
client-side (SPA): it fetches only the loader JSON (prefetched on hover) and patches the DOM.

Reactivity: Signal / computed / effect (fine-grained) and hooks (use_state, use_effect,
use_memo, use_ref, use_signal). A component re-renders when state or a signal it read changes, or
when its parent passes different props (shallow compare: unchanged props skip the subtree).
Keyed children (key=...) keep identity across reorders.
"""
import json
import re
import sys

IS_BROWSER = sys.platform == "emscripten"
__all__ = ["App", "Signal", "computed", "effect", "flush", "h", "el", "static", "Link", "use_state",
           "use_signal", "use_effect", "use_memo", "use_ref", "use_router", "navigate",
           "render_to_string", "mount", "boot", "IS_BROWSER"]

# ---- reactivity ---------------------------------------------------------------------------------
_observer = None   # who is reading signals right now (component instance, effect or computed)
_pending = []      # invalidated observers waiting for flush()
_post = []         # use_effect callbacks to run after the DOM is patched
_flushing = False
_scheduler = None  # browser: schedules flush() on the next tick


class _Observer:
    __slots__ = ()

    def _begin(self):
        for s in self.deps:
            s._subs.discard(self)
        self.deps = set()

    def invalidate(self):
        if not self.dirty:
            self.dirty = True
            _pending.append(self)
            if _scheduler and not _flushing:
                _scheduler()


class Signal:
    """s = Signal(0); s.value (tracked read) / s() / s.peek() (untracked); s.value = 1 or s.set(fn)"""
    __slots__ = ("_v", "_subs")

    def __init__(self, value=None):
        self._v = value
        self._subs = set()

    @property
    def value(self):
        o = _observer
        if o is not None:
            self._subs.add(o)
            o.deps.add(self)
        return self._v

    @value.setter
    def value(self, v):
        old = self._v
        if v is old or (type(v) is type(old) and type(v) in _SCALARS and v == old):
            return
        self._v = v
        for o in tuple(self._subs):
            o.invalidate()

    __call__ = value.fget

    def peek(self):
        return self._v

    def set(self, v):
        """set(value) or set(fn): fn gets the current value"""
        self.value = v(self._v) if callable(v) else v


_SCALARS = frozenset((int, float, str, bool, bytes, tuple, frozenset, type(None)))


class computed(_Observer):
    """derived signal: c = computed(lambda: a.value * 2); c.value. Lazy, cached until a dependency changes."""
    __slots__ = ("fn", "_v", "_subs", "deps", "dirty", "stale")

    def __init__(self, fn):
        self.fn = fn
        self._subs = set()
        self.deps = set()
        self.dirty = False
        self.stale = True

    def invalidate(self):  # propagate synchronously; recompute on next read
        if not self.stale:
            self.stale = True
            for o in tuple(self._subs):
                o.invalidate()

    @property
    def value(self):
        global _observer
        if self.stale:
            self._begin()
            prev, _observer = _observer, self
            try:
                self._v = self.fn()
            finally:
                _observer = prev
            self.stale = False
        o = _observer
        if o is not None:
            self._subs.add(o)
            o.deps.add(self)
        return self._v

    __call__ = value.fget

    def peek(self):
        return self._v


class effect(_Observer):
    """e = effect(fn): runs fn now, and again (on flush) whenever a signal it read changes.
    fn may return a cleanup function. e.dispose() stops it."""
    __slots__ = ("fn", "deps", "dirty", "cleanup", "depth")

    def __init__(self, fn):
        self.fn = fn
        self.deps = set()
        self.dirty = False
        self.cleanup = None
        self.depth = 1 << 30
        self.run()

    def run(self):
        global _observer
        self.dirty = False
        if self.cleanup:
            self.cleanup()
        self._begin()
        prev, _observer = _observer, self
        try:
            self.cleanup = self.fn()
        finally:
            _observer = prev

    def dispose(self):
        self._begin()
        self.dirty = True  # never re-queued
        if self.cleanup:
            self.cleanup()
            self.cleanup = None


def flush():
    """apply pending updates now: re-render dirty components (parents first), rerun effects, then
    run use_effect callbacks. The browser does this automatically after events and on the next tick."""
    global _flushing
    if _flushing:
        return
    _flushing = True
    try:
        for _ in range(100):
            if not _pending and not _post:
                return
            while _pending:
                batch = sorted(_pending, key=_depth)
                del _pending[:]
                for o in batch:
                    if o.dirty:
                        o.run()
            post = _post[:]
            del _post[:]
            for f in post:
                f()
        raise RuntimeError("hayabusa.view: updates keep triggering updates (100 rounds)")
    finally:
        _flushing = False


def _depth(o):
    return o.depth


# ---- virtual nodes ------------------------------------------------------------------------------
class VNode:
    """tag: str (element), function (component) or None (text, the text is in props)"""
    __slots__ = ("tag", "props", "children", "key", "dom", "inst", "ev", "html")

    def __init__(self, tag, props, children, key=None):
        self.tag = tag
        self.props = props
        self.children = children
        self.key = key
        self.dom = self.inst = self.ev = self.html = None


_PN = {"className": "class", "class_": "class", "htmlFor": "for", "for_": "for", "html_for": "for"}


def _pname(k):
    """prop name -> DOM name; event handlers become '@click'"""
    n = _PN.get(k)
    if n is None:
        if k.startswith("on_"):
            n = "@" + k[3:].replace("_", "")
        elif k[:2] == "on" and len(k) > 2 and k[2].isupper():
            n = "@" + k[2:].lower()
        else:
            n = k.rstrip("_").replace("_", "-")
        _PN[k] = n
    return n


def h(tag, props=None, *children):
    """h("div", {"class_": "x", "on_click": fn}, child, ...) or h(Component, {"prop": 1}, child)"""
    if _ssr and _tid() == _ssr_tid:
        return _ssr_h(tag, props or {}, children)
    key = None
    if props:
        if "key" in props:
            props = dict(props)
            key = props.pop("key")
        if type(tag) is str:
            pn = _PN
            props = {pn.get(k) or _pname(k): v for k, v in props.items()}
    else:
        props = {}
    kids = []
    if children:
        _flatten(children, kids)
    if type(tag) is str:
        return VNode(tag, props, kids, key)
    if kids:
        props = dict(props, children=kids)
    return VNode(tag, props, None, key)


def _flatten(items, out):
    for c in items:
        t = type(c)
        if t is VNode:
            out.append(c)
        elif t is str or t is int or t is float:
            s = c if t is str else str(c)
            if not s:
                continue
            if out and out[-1].tag is None:  # merge adjacent text: the browser parses it as one node
                s = out.pop().props + s
            out.append(VNode(None, s, None))
        elif c is None or c is True or c is False:
            continue
        elif t is list or t is tuple or hasattr(c, "__iter__"):
            _flatten(c, out)
        else:
            _flatten((str(c),), out)


class _El:
    """el.div(*children, **props): el.div("hi", class_="box", on_click=fn, key=1)"""

    def __getattr__(self, tag):
        start, end, void = f"<{tag}>", f"</{tag}>", tag in _VOID

        def make(*children, **props):
            if _ssr and _tid() == _ssr_tid:
                if not props and len(children) == 1 and not void:  # hot path: <td>text</td>
                    c = children[0]
                    t = type(c)
                    if t is _Html:
                        return _Html(start + c + end)
                    if t is str:
                        return _Html(start + _esc(c) + end)
                    if t is int:
                        return _Html(start + str(c) + end)
                return _ssr_h(tag, props, children)
            return h(tag, props, *children)
        make.__name__ = tag
        setattr(self, tag, make)
        return make


el = _El()


def static(vnode):
    """mark a subtree that never changes: its HTML is rendered once and reused on every request,
    and client re-renders skip it. Use each static node in one place only (hoist to module level)."""
    vnode.html = render_to_string(vnode)
    return vnode


# ---- component instances + hooks ----------------------------------------------------------------
_inst = None   # component currently rendering
_ssr = 0       # >0 while rendering to a string: effects are not run
_ssr_tid = 0   # the thread that is rendering to a string; other threads still build ordinary nodes meanwhile
_tid = int     # -> id of the current thread (browser: one thread, always 0)
_render_lock = None  # server: the renderer keeps its state in module globals, so renders take turns
if not IS_BROWSER:   # handlers on several threads may render; the browser has one thread and imports nothing more
    import threading
    _tid, _render_lock = threading.get_ident, threading.RLock()


class _Instance(_Observer):
    __slots__ = ("fn", "props", "hooks", "hi", "vnode", "deps", "dirty", "depth", "alive")

    def __init__(self, fn, props, depth):
        self.fn = fn
        self.props = props
        self.hooks = []
        self.deps = set()
        self.dirty = False
        self.depth = depth
        self.vnode = None
        self.alive = True

    def render(self):
        global _observer, _inst
        self._begin()
        po, pi = _observer, _inst
        _observer = _inst = self
        self.hi = 0
        try:
            out = self.fn(**self.props)
        finally:
            _observer, _inst = po, pi
        self.dirty = False
        if type(out) is VNode:
            return out
        kids = []
        _flatten((out,), kids)
        if len(kids) == 1:
            return kids[0]
        raise TypeError(f"component {getattr(self.fn, '__name__', self.fn)} must return one element, got {len(kids)}")

    def run(self):  # invalidated by state/signal
        if self.alive:
            self.update()

    def update(self):
        old = self.vnode
        new = self.render()
        d = _dom(old)
        _patch(old, new, d.parentNode, self.depth)
        self.vnode = new


def _hook():
    global _inst
    i = _inst
    if i is _LAZY:
        i = _inst = _SSRInst()
        i.hooks = []
        i.hi = 0
    elif i is None:
        raise RuntimeError("hooks can only be called while a component renders")
    k = i.hi
    i.hi = k + 1
    return i, k


def use_signal(initial=None):
    """a Signal owned by this component (fine-grained: pass it down, read .value where needed)"""
    i, k = _hook()
    if k == len(i.hooks):
        i.hooks.append(Signal(initial() if callable(initial) else initial))
    return i.hooks[k]


def use_state(initial=None):
    """value, set_value = use_state(0); set_value(5) or set_value(lambda v: v + 1)"""
    s = use_signal(initial)
    return s.value, s.set


class _Ref:
    __slots__ = ("current",)

    def __init__(self, v):
        self.current = v


def use_ref(initial=None):
    i, k = _hook()
    if k == len(i.hooks):
        i.hooks.append(_Ref(initial))
    return i.hooks[k]


def use_memo(fn, deps):
    i, k = _hook()
    if k == len(i.hooks):
        i.hooks.append([tuple(deps), fn()])
    else:
        slot = i.hooks[k]
        if slot[0] != tuple(deps):
            slot[0] = tuple(deps)
            slot[1] = fn()
    return i.hooks[k][1]


class _EffectHook:
    __slots__ = ("deps", "cleanup")


def use_effect(fn, deps=None):
    """run fn after the DOM is updated (browser only, never during SSR); deps=None every render,
    deps=[] once on mount. fn may return a cleanup, called before the next run and on unmount."""
    i, k = _hook()
    if k == len(i.hooks):
        slot = _EffectHook()
        slot.deps = slot.cleanup = None
        i.hooks.append(slot)
        changed = True
    else:
        slot = i.hooks[k]
        changed = deps is None or slot.deps is None or tuple(deps) != slot.deps
    if _ssr or not changed:
        return
    slot.deps = None if deps is None else tuple(deps)

    def run():
        if not i.alive:
            return
        if slot.cleanup:
            slot.cleanup()
        slot.cleanup = fn()
    _post.append(run)


# ---- SSR ----------------------------------------------------------------------------------------
_VOID = frozenset("area base br col embed hr img input link meta source track wbr".split())


def _esc(s):
    if "&" in s:
        s = s.replace("&", "&amp;")
    if "<" in s:
        s = s.replace("<", "&lt;")
    if ">" in s:
        s = s.replace(">", "&gt;")
    if '"' in s:
        s = s.replace('"', "&quot;")
    return s


def _style(v):
    return v if type(v) is str else ";".join(f"{k.replace('_', '-')}:{x}" for k, x in v.items())


class _Html(str):
    """already-rendered, already-escaped HTML (what h() returns while rendering to a string)"""
    __slots__ = ()


_OPEN = {}
_CLOSE = {}


class _SSRInst:
    __slots__ = ("hooks", "hi", "alive")


_LAZY = object()  # SSR component that has not called a hook yet: no instance allocated


def _ssr_component(fn, props):
    global _inst
    prev, _inst = _inst, _LAZY
    try:
        out = fn(**props)
    finally:
        _inst = prev
    if type(out) is _Html:
        return out
    buf = []
    _ssr_kids((out,), buf)
    return _Html("".join(buf))


def _ssr_h(tag, props, children):
    """SSR fast path: render this element now, children are already HTML. No VNodes are built."""
    if type(tag) is not str:
        if "key" in props:
            props = props.copy()
            del props["key"]
        if children:
            buf = []
            _ssr_kids(children, buf)
            props = dict(props, children=[_Html("".join(buf))])
        return _ssr_component(tag, props)
    if props:
        a = ["<", tag]
        pn = _PN
        for k, x in props.items():
            if x is None or x is False:
                continue
            k = pn.get(k) or _pname(k)
            if k[0] == "@" or k == "key" or k == "ref":
                continue
            if x is True:
                a.append(" " + k)
            else:
                if k == "style":
                    x = _style(x)
                a.append(f' {k}="{_esc(x if type(x) is str else str(x))}"')
        a.append(">")
        start = "".join(a)
    else:
        start = _OPEN.get(tag) or _OPEN.setdefault(tag, f"<{tag}>")
    if tag in _VOID:
        return _Html(start)
    end = _CLOSE.get(tag) or _CLOSE.setdefault(tag, f"</{tag}>")
    if len(children) == 1:  # most common: one text or element child, no list needed
        c = children[0]
        t = type(c)
        if t is _Html:
            return _Html(start + c + end)
        if t is str:
            return _Html(start + _esc(c) + end)
        if t is int:
            return _Html(start + str(c) + end)
    if not children:
        return _Html(start + end)
    buf = [start]
    for c in children:
        if type(c) is _Html:
            buf.append(c)
        else:
            _ssr_kids((c,), buf)
    buf.append(end)
    return _Html("".join(buf))


def _ssr_kids(items, out):
    for c in items:
        t = type(c)
        if t is _Html:
            out.append(c)
        elif t is str:
            out.append(_esc(c))
        elif t is int or t is float:
            out.append(str(c))
        elif c is None or c is True or c is False:
            continue
        elif t is VNode:
            _ssr_node(c, out.append)
        elif t is list or t is tuple or hasattr(c, "__iter__"):
            _ssr_kids(c, out)
        else:
            out.append(_esc(str(c)))


def _ssr_node(v, out):
    if v.html is not None:
        out(v.html)
        return
    t = v.tag
    if t is None:
        out(_esc(v.props))
    elif type(t) is str:
        if v.props:
            a = ["<", t]
            for k, x in v.props.items():
                if x is None or x is False or k[0] == "@" or k == "ref":
                    continue
                if x is True:
                    a.append(" " + k)
                else:
                    if k == "style":
                        x = _style(x)
                    a.append(f' {k}="{_esc(x if type(x) is str else str(x))}"')
            a.append(">")
            out("".join(a))
        else:
            out(f"<{t}>")
        if t not in _VOID:
            for c in v.children:
                _ssr_node(c, out)
            out(f"</{t}>")
    else:
        out(_ssr_component(t, v.props))


def render_to_string(vnode):
    """-> HTML. Safe to call from several threads: renders take turns."""
    global _ssr, _ssr_tid, _observer
    buf = []
    lock = _render_lock
    if lock:
        lock.acquire()
    _ssr_tid = _tid()  # before the count: another thread must never see a render in progress as its own
    _ssr += 1
    prev, _observer = _observer, None  # SSR never subscribes (no leak on the server)
    try:
        _ssr_node(vnode, buf.append)
    finally:
        _ssr -= 1
        _observer = prev
        if lock:
            lock.release()
    return "".join(buf)


# ---- DOM (browser, or any object with the same API) ---------------------------------------------
_doc = None
_win = None
_proxy = None  # pyodide.ffi.create_proxy in the browser


def set_dom(document, window=None, create_proxy=None):
    """use a DOM implementation (boot() does this in the browser; tests pass a fake one)"""
    global _doc, _win, _proxy
    _doc, _win, _proxy = document, window, create_proxy


def _dom(v):
    while v.inst is not None:
        v = v.inst.vnode
    return v.dom


_DOM_PROPS = frozenset(("value", "checked", "selected"))


def _set(d, k, x):
    if k in _DOM_PROPS:
        setattr(d, k, "" if x is None and k == "value" else x)
    elif x is None or x is False:
        d.removeAttribute(k)
    elif x is True:
        d.setAttribute(k, "")
    else:
        d.setAttribute(k, _style(x) if k == "style" else x if type(x) is str else str(x))


def _listen(v, d, name, fn):
    box = v.ev
    if box is None:
        box = v.ev = {}
    if name not in box:
        def handler(e, box=box, name=name):
            f = box[name][0]
            if f is not None:
                _call(f, e)
        p = _proxy(handler) if _proxy else handler
        box[name] = [fn, p]
        d.addEventListener(name, p)
    else:
        box[name][0] = fn


def _call(f, e):
    r = f(e)
    if hasattr(r, "__await__"):  # async handler: flush again when it finishes
        import asyncio
        asyncio.ensure_future(_await_flush(r))
    flush()


async def _await_flush(coro):
    try:
        await coro
    finally:
        flush()


def _props(v, d, old):
    for k, x in v.props.items():
        if k[0] == "@":
            _listen(v, d, k[1:], x)
        elif k == "ref":
            x.current = d
        elif k in _DOM_PROPS:
            if old is None or getattr(d, k) != x:  # don't reset an input the user is typing in
                _set(d, k, x)
        elif old is None or old.get(k, None) != x:
            if old is None and (x is None or x is False):
                continue
            _set(d, k, x)
    if old:
        for k in old:
            if k not in v.props:
                if k[0] == "@":
                    v.ev[k[1:]][0] = None
                elif k != "ref":
                    _set(d, k, None)


def _mount(v, parent, before, depth):
    t = v.tag
    if t is None:
        d = v.dom = _doc.createTextNode(v.props)
    elif type(t) is str:
        d = v.dom = _doc.createElement(t)
        _props(v, d, None)
        for c in v.children:
            _mount(c, d, None, depth)
    else:
        i = v.inst = _Instance(t, v.props, depth + 1)
        i.vnode = i.render()
        _mount(i.vnode, parent, before, depth + 1)
        return
    parent.insertBefore(d, before)


def _unmount(v, remove):
    i = v.inst
    if i is not None:
        i.alive = False
        i._begin()
        for slot in i.hooks:
            if type(slot) is _EffectHook and slot.cleanup:
                slot.cleanup()
        _unmount(i.vnode, remove)
        return
    if v.ev:
        for name, (f, p) in v.ev.items():
            v.dom.removeEventListener(name, p)
            if p is not f and hasattr(p, "destroy"):
                p.destroy()
    if v.children:
        for c in v.children:
            _unmount(c, False)
    if remove:
        d = v.dom
        d.parentNode.removeChild(d)


def _same(a, b):
    if a is b:
        return True
    if len(a) != len(b):
        return False
    for k, x in a.items():
        if k not in b or b[k] is not x and b[k] != x:
            return False
    return True


def _patch(o, n, parent, depth):
    if o is n:
        return
    t = n.tag
    if o.tag is not t or o.key != n.key:
        d = _dom(o)
        _mount(n, parent, d, depth)
        _unmount(o, True)
        return
    if t is None:
        d = n.dom = o.dom
        if o.props != n.props:
            d.data = n.props
    elif type(t) is str:
        d = n.dom = o.dom
        n.ev = o.ev
        _props(n, d, o.props)
        _patch_children(d, o.children, n.children, depth)
    else:
        i = n.inst = o.inst
        if not i.dirty and _same(i.props, n.props):
            return  # same props, no state change: skip the subtree
        i.props = n.props
        i.update()


def _patch_children(d, olds, news, depth):
    if not olds:
        for c in news:
            _mount(c, d, None, depth)
        return
    if not news:
        for c in olds:
            _unmount(c, True)
        return
    if news[0].key is None or olds[0].key is None:  # by position
        m = min(len(olds), len(news))
        for k in range(m):
            _patch(olds[k], news[k], d, depth)
        for c in news[m:]:
            _mount(c, d, None, depth)
        for c in olds[m:]:
            _unmount(c, True)
        return
    by_key = {c.key: c for c in olds}
    for c in news:
        o = by_key.pop(c.key, None)
        if o is None:
            _mount(c, d, None, depth)
        else:
            _patch(o, c, d, depth)
    for o in by_key.values():
        _unmount(o, True)
    anchor = None  # put nodes in order, walking backwards; only out-of-place nodes move
    for c in reversed(news):
        x = _dom(c)
        if x.nextSibling != anchor:
            d.insertBefore(x, anchor)
        anchor = x


def _hydrate(v, d, parent, depth):
    """adopt server-rendered DOM node d for vnode v; replace it if it does not match"""
    t = v.tag
    if t is not None and type(t) is not str:
        i = v.inst = _Instance(t, v.props, depth + 1)
        i.vnode = i.render()
        _hydrate(i.vnode, d, parent, depth + 1)
        return
    if d is None or (d.nodeType != 3 if t is None else (d.nodeType != 1 or d.tagName.lower() != t)):
        _mount(v, parent, d, depth)
        if d is not None:
            parent.removeChild(d)
        return
    v.dom = d
    if t is None:
        if d.data != v.props:
            d.data = v.props
        return
    for k, x in v.props.items():
        if k[0] == "@":
            _listen(v, d, k[1:], x)
        elif k == "ref":
            x.current = d
        elif k in _DOM_PROPS:
            _set(d, k, x)
    cur = d.firstChild
    for c in v.children:
        while cur is not None and cur.nodeType == 8:  # comments
            cur = cur.nextSibling
        nxt = cur.nextSibling if cur is not None else None
        _hydrate(c, cur, d, depth)
        cur = nxt
    while cur is not None:  # extra server nodes
        nxt = cur.nextSibling
        d.removeChild(cur)
        cur = nxt


# ---- app / router -------------------------------------------------------------------------------
class Route:
    __slots__ = ("path", "component", "title", "revalidate", "rx", "names", "loader", "prerender")

    def __init__(self, path, component, title, revalidate, prerender):
        self.path, self.component, self.title, self.revalidate = path, component, title, revalidate
        self.prerender = prerender
        self.loader = None
        self.names = []
        rx = ""
        for part in re.split(r"(:\w+|\*)", path):
            if part == "*":
                rx += "(?P<_>.*)"
                self.names.append("_")
            elif part.startswith(":"):
                rx += f"(?P<{part[1:]}>[^/]+)"
                self.names.append(part[1:])
            else:
                rx += re.escape(part)
        self.rx = re.compile(rx + "$")


class App:
    """pages + an optional layout(children, path) wrapping every page"""

    def __init__(self, layout=None, head=""):
        self.routes = []
        self.layout = layout
        self.head = head  # extra raw HTML for <head> (trusted)

    def page(self, path, title=None, revalidate=None, prerender=None):
        """@ui.page("/x/:id", title="X" or lambda data: ..., revalidate=seconds) def X(data, params)
        prerender: None = automatic static optimization: a page with no loader and no
        path params is rendered once per worker and served from memory. False = render every request."""
        def deco(fn):
            self.routes.append(Route(path, fn, title, revalidate, prerender))
            return fn
        return deco

    def loader(self, path):
        """server side: @ui.loader("/x/:id") def load(params, query) -> dict (JSON-able) passed as data.
        Register loaders in server code so DB imports never reach the browser."""
        def deco(fn):
            for r in self.routes:
                if r.path == path:
                    r.loader = fn
                    return fn
            raise KeyError(f"no page {path!r}")
        return deco

    def match(self, path):
        for r in self.routes:
            m = r.rx.match(path)
            if m:
                return r, m.groupdict()
        return None, None


class _Loc:
    __slots__ = ("path", "route", "params", "data")


_location = Signal(None)


def _Root(ui):
    loc = _location.value
    page = h(loc.route.component, {"data": loc.data, "params": loc.params})
    return h(ui.layout, {"children": [page], "path": loc.path}) if ui.layout else page


class _Router:
    __slots__ = ("path", "params", "navigate")


def use_router():
    """r.path, r.params, r.navigate(url)"""
    loc = _location.value
    r = _Router()
    r.path, r.params, r.navigate = loc.path, loc.params, navigate
    return r


def Link(*children, href, prefetch=True, **props):
    """<a> that navigates client-side; data is prefetched on hover/focus"""
    if _ssr and _tid() == _ssr_tid:  # server: plain <a>, no handlers
        return _ssr_h("a", dict(props, href=href) if props else {"href": href}, children)

    def click(e):
        if e.button or e.metaKey or e.ctrlKey or e.shiftKey or e.altKey:
            return  # new tab etc: let the browser do it
        e.preventDefault()
        return navigate(href)

    def warm(e):
        _prefetch(href)
    props = dict(props, href=href, on_click=click)
    if prefetch:
        props["on_mouseenter"] = props["on_focus"] = warm
    return h("a", props, *children)


# client state
_ui = None
_cache = {}   # url -> (expires, future-or-data)
_fetch_json = None  # async (url) -> (status, obj); set by boot(), tests replace it
PREFETCH_TTL = 30.0


def _now():
    import time
    return time.monotonic()


def _prefetch(url):
    import asyncio
    hit = _cache.get(url)
    if hit and hit[0] > _now():
        return hit[1]
    fut = asyncio.ensure_future(_fetch_json("/_fv/data?p=" + _quote(url)))
    _cache[url] = (_now() + PREFETCH_TTL, fut)
    if len(_cache) > 200:
        _cache.pop(next(iter(_cache)))
    return fut


def _quote(url):
    from urllib.parse import quote
    return quote(url, safe="/")


async def navigate(url, push=True):
    """client-side navigation: fetch the page's data, swap the page, update history"""
    status, st = await _prefetch(url)
    if status != 200:
        _cache.pop(url, None)
        _win.location.href = url  # let the server render errors / unknown pages
        return
    _go(st)
    if push:
        _win.history.pushState(None, "", url)
        _win.scrollTo(0, 0)
    flush()


def _go(st):
    path = st["path"].split("?", 1)[0]
    r, params = _ui.match(path)
    loc = _Loc()
    loc.path, loc.route, loc.params, loc.data = st["path"], r, params, st["data"]
    _location.value = loc
    if st.get("title") is not None and _doc is not None:
        _doc.title = st["title"]


def boot(ui, root_id="__fv"):
    """browser entry: hydrate the server-rendered page and take over navigation"""
    global _ui, _scheduler, _fetch_json
    _ui = ui
    if IS_BROWSER:
        import asyncio
        import js
        from pyodide.ffi import create_proxy
        from pyodide.http import pyfetch
        set_dom(js.document, js.window, create_proxy)

        async def fetch_json(url):
            r = await pyfetch(url)
            return r.status, (await r.json() if r.status == 200 else None)
        _fetch_json = fetch_json
        tick = create_proxy(flush)
        _scheduler = lambda: js.setTimeout(tick, 0)
        js.window.addEventListener("popstate", create_proxy(
            lambda e: asyncio.ensure_future(navigate(js.location.pathname + js.location.search, push=False))))
    st = json.loads(_doc.getElementById("__FV").textContent)
    _go(st)
    _cache[st["path"]] = (_now() + PREFETCH_TTL, _done((200, st)))
    root = _doc.getElementById(root_id)
    v = h(_Root, {"ui": ui})
    _hydrate(v, root.firstChild, root, 0)
    flush()
    return v


def _done(value):
    import asyncio
    f = asyncio.get_event_loop().create_future()
    f.set_result(value)
    return f


# ---- server: hayabusa integration --------------------------------------------------------------
PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.27.2/full/pyodide.js"
_BOOT = """<script src="%s"></script><script>(async()=>{const py=await loadPyodide();
for(const m of %s){const p=m.split(".");for(let i=1;i<p.length;i++){const d=p.slice(0,i).join("/");
try{py.FS.mkdir(d)}catch(e){}py.FS.writeFile(d+"/__init__.py","")}
py.FS.writeFile(p.join("/")+".py",await (await fetch("/_fv/src/"+m+".py")).text())}
await py.runPythonAsync("import hayabusa.view as v,%s as m;v.boot(m.%s)")})()</script>"""


def _embed(obj):
    """JSON safe inside <script>: no </script>, <!--, or & entity tricks"""
    return json.dumps(obj, separators=(",", ":"), default=str).replace("<", "\\u003c") \
        .replace(">", "\\u003e").replace("&", "\\u0026")


class _Page:
    __slots__ = ("status", "title", "body", "data")


def render_page(ui, path, query=None):
    """server: resolve + load + render. Returns _Page (status 404 when no route matches)."""
    p = _Page()
    r, params = ui.match(path.split("?", 1)[0])
    if r is None:
        p.status, p.title, p.body, p.data = 404, "Not found", "<h1>404</h1>", None
        return p
    data = r.loader(params, query or {}) if r.loader else {}
    loc = _Loc()
    loc.path, loc.route, loc.params, loc.data = path, r, params, data
    global _location
    lock = _render_lock  # loaders run on pool threads; the location is module state like the renderer's
    if lock:
        lock.acquire()
    saved, _location = _location, Signal(loc)
    try:
        p.body = render_to_string(h(_Root, {"ui": ui}))
    finally:
        _location = saved
        if lock:
            lock.release()
    t = r.title
    p.status, p.title, p.data = 200, (t(data) if callable(t) else t), data
    return p


def mount(app, ui, module, attr="ui", client=True, pyodide=PYODIDE, extra_modules=()):
    """register every page of `ui` on a hayabusa Hayabusa app, plus:
      GET /_fv/data?p=/path  -> {"path", "title", "data"} for client navigation
      GET /_fv/src/<m>.py    -> hayabusa.view + the shared UI module (only those) for Pyodide
    module: import name of the file that defines `ui` (it must import nothing server-only).
    Register loaders before calling mount(): a page with a loader is served as a @threaded handler,
    so the loader may query a database without stalling the worker."""
    import importlib
    import time
    from urllib.parse import parse_qsl
    srcs = {}
    for m in (__name__, module, *extra_modules):
        f = importlib.import_module(m).__file__
        with open(f, "rb") as fh:
            srcs[m] = fh.read()
    boot_js = _BOOT % (pyodide, json.dumps([__name__, module, *extra_modules]), module, attr) if client else ""
    head = ui.head
    cache = {}  # ISR: key -> (expires, bytes); per worker process

    def cached(key, ttl, make):
        if ttl:
            hit = cache.get(key)
            now = time.monotonic()
            if hit and hit[0] > now:
                return hit[1]
            out = make()
            if out[0] == 200:
                if len(cache) >= 1000:
                    cache.clear()
                cache[key] = (now + ttl, out)
            return out
        return make()

    def html_for(path, query):
        p = render_page(ui, path, query)
        st = _embed({"path": path, "title": p.title, "data": p.data})
        doc = (f'<!doctype html><html><head><meta charset="utf-8"><title>{_esc(p.title or "")}</title>{head}</head>'
               f'<body><div id="__fv">{p.body}</div><script id="__FV" type="application/json">{st}</script>'
               f'{boot_js}</body></html>')
        return p.status, doc.encode()

    def page_handler(r):
        def handler(c):
            q = c.req.raw_query
            path = c.req.path + ("?" + q if q else "")
            ttl = r.revalidate
            if ttl is None and r.prerender is not False and r.loader is None and not r.names:
                ttl = 1e12  # static page: render once per worker
            status, body = cached(path, ttl, lambda: html_for(path, c.req.query() if q else None))
            return c.body(body, status, content_type="text/html; charset=UTF-8")
        if r.loader is not None:
            handler._threaded = True
        return handler

    def data_handler(c):
        url = c.req.query("p") or "/"
        if not url.startswith("/"):
            return c.json({"error": "bad path"}, 400)
        path, _, q = url.partition("?")
        r, _ = ui.match(path)
        if r is None:
            return c.json({"error": "not found"}, 404)

        def make():
            query = dict(parse_qsl(q)) if q else None
            p = render_data(ui, r, url, path, query)
            return 200, json.dumps(p, separators=(",", ":"), default=str).encode()
        status, body = cached("data:" + url, r.revalidate, make)
        return c.body(body, status, content_type="application/json")

    def src_handler(c):
        name = c.req.param("name")
        if not name.endswith(".py") or name[:-3] not in srcs:
            return c.text("not found", 404)
        return c.body(srcs[name[:-3]], content_type="text/x-python; charset=UTF-8",
                      headers={"Cache-Control": "no-cache"})

    data_handler._threaded = True  # it runs loaders
    for r in ui.routes:
        app.get(r.path)(page_handler(r))
    app.get("/_fv/data")(data_handler)
    app.get("/_fv/src/:name")(src_handler)
    return app


def render_data(ui, r, url, path, query):
    params = r.rx.match(path).groupdict()
    data = r.loader(params, query or {}) if r.loader else {}
    t = r.title
    return {"path": url, "title": t(data) if callable(t) else t, "data": data}
