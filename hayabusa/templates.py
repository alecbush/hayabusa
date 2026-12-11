"""hayabusa.templates: a small template engine that compiles each template to Python code once.

    {{ expr }}                      output, HTML-escaped
    {{! expr }}                     raw output (only for HTML you trust)
    {{ expr | json }}               JSON, safe inside <script> (not for attributes)
    {% for x in xs %} ... {% end %}             any Python for / if / elif / else / while header
    {% include "nav.html" %}                    paste another file
    {% extends "base.html" %}                   first tag of a child template
    {% block title %} ... {% endblock %}        a region a child template may replace

    render = template("<p>Hello {{ name }}</p>")            # from a string
    render(name="Ann")

    views = Templates("templates")                          # from a directory (c.render uses app.templates)
    views.render("index.html", title="Home")

Templates are trusted code (expressions run as Python): never build one from user input. Values are
escaped on output, so user *data* is safe to pass in.
"""
import builtins
import json
import keyword
import os
import re

__all__ = ["template", "Templates", "TemplateError"]

_split = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})", re.S).split
_BLOCK = re.compile(r"\{%\s*(?:block\s+(\w+)|endblock)\s*%\}")
_INCLUDE = re.compile(r'\{%\s*include\s+"([^"]+)"\s*%\}')
_EXTENDS = re.compile(r'\s*\{%\s*extends\s+"([^"]+)"\s*%\}')
_PIPE = re.compile(r"\|\s*json\s*$")  # only a known filter name: any other "|" is Python's or


class TemplateError(Exception):
    pass


_SPECIAL = re.compile("[&<>\"']").search


def _e(v):
    if type(v) is int:
        return str(v)
    s = str(v)
    if _SPECIAL(s) is None:  # most values need no escaping: one scan instead of five replaces
        return s
    # html.escape(s) written out: one call less on the hottest path of a render
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#x27;")


def _json(v):
    # \u escapes keep "</script>" and "<!--" from ending the script; ensure_ascii covers U+2028/2029
    return json.dumps(v).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")



try:  # the Rust core's escape() gives the same text faster; HAYABUSA_CORE=0 turns it off, as in the server
    if os.environ.get("HAYABUSA_CORE") == "0":
        raise ImportError
    import hayabusa_core
    _e_native = getattr(hayabusa_core, "escape", None)
except ImportError:
    _e_native = None
_escape = _e_native or _e  # the one compiled templates call as _e


def template(src, name="template"):
    """compile template source -> render(**values) -> str"""
    lines, ind, run = ["_o = []", "_a = _o.append"], 0, []  # run: adjacent output tokens as (is expr, text)

    def flush():
        # one append per run: 'text%stext' % (expr,) compiles to a single string build (Python 3.11+)
        args = ", ".join(t for x, t in run if x)
        if args:
            fmt = "".join("%s" if x else t.replace("%", "%%") for x, t in run)
            lines.append("%s_a(%r %% (%s,))" % (" " * ind, fmt, args))
        elif run:
            lines.append("%s_a(%r)" % (" " * ind, "".join(t for _, t in run)))
        run.clear()

    for tok in _split(src):
        if tok.startswith("{{"):
            x = tok[2:-2].strip()
            raw = x[:1] == "!"
            if raw:
                x = x[1:]
            m = _PIPE.search(x)
            run.append((True, "_ejson(%s)" % x[:m.start()] if m else ("str(%s)" if raw else "_e(%s)") % x))
        elif tok.startswith("{%"):
            flush()
            s = tok[2:-2].strip()
            if s.startswith("end"):
                ind -= 1
            elif s == "else" or s.startswith("elif "):
                lines.append(" " * (ind - 1) + s + ":")
            else:
                lines.append(" " * ind + s + ":")
                ind += 1
            if ind < 0 or (ind == 0 and not s.startswith("end")):
                raise TemplateError("%s: {%% %s %%} has no open block" % (name, s))
        elif tok:
            run.append((False, tok))
    flush()
    if ind:
        raise TemplateError("%s: %d block(s) not closed with {%% end %%}" % (name, ind))
    try:
        code = compile("\n".join(lines), "<%s>" % name, "exec")
    except SyntaxError as e:
        raise TemplateError("%s: %s in %r" % (name, e.msg, (e.text or "").strip())) from None
    body = "".join("\n    " + ln for ln in lines) + "\n    return ''.join(_o)"
    fns = {}  # value names, in the order given -> the template as a function taking them, compiled on first use

    def render(**ctx):
        # the same code as a function body: its names are locals, which Python reads faster than the globals
        # of exec(); values with names a parameter cannot have fall back to exec()
        names = tuple(ctx)
        fn = fns.get(names)
        if fn is None and len(fns) < 64 and all(n.isidentifier() and not keyword.iskeyword(n) and n not in ("_e", "_ejson") for n in names):
            g = {"_e": _escape, "_ejson": _json, "__builtins__": builtins}
            exec(compile("def _t(%s):%s" % (", ".join(names), body), "<%s>" % name, "exec"), g)
            fn = fns[names] = g["_t"]
        if fn is not None:
            return fn(**ctx)
        ctx["_e"], ctx["_ejson"] = _escape, _json
        exec(code, ctx)
        return "".join(ctx["_o"])
    return render


def _blocks(src, name):
    """-> {block name: inner source} for every block in src, nested ones included"""
    out, stack = {}, []
    for m in _BLOCK.finditer(src):
        if m.group(1):
            stack.append((m.group(1), m.end()))
        elif not stack:
            raise TemplateError("%s: {%% endblock %%} without a block" % name)
        else:
            block, start = stack.pop()
            out[block] = src[start:m.start()]
    if stack:
        raise TemplateError("%s: block %r is not closed with {%% endblock %%}" % (name, stack[-1][0]))
    return out


def _fill(src, over):
    """replace the body of each block of src named in `over`; the block tags stay for the next level"""
    out, pos, depth, skip = [], 0, 0, None
    for m in _BLOCK.finditer(src):
        if m.group(1):
            depth += 1
            if skip is None and m.group(1) in over:
                out += [src[pos:m.end()], over[m.group(1)]]
                skip = depth
        else:
            if skip == depth:
                pos, skip = m.start(), None
            depth -= 1
    out.append(src[pos:])
    return "".join(out)


class Templates:
    """the template files under one directory, compiled on first use.
    reload=True re-reads a template when its file, or one it includes or extends, changes (development)."""

    def __init__(self, directory, reload=False):
        self.directory = os.path.realpath(directory)
        self.reload = reload
        self._cache = {}  # name -> (render, [(path, mtime), ...])

    def _source(self, name, deps, depth=0):
        """source of `name` with includes pasted and inheritance applied (block tags still in place)"""
        path = os.path.realpath(os.path.join(self.directory, name))
        if depth > 20:
            raise TemplateError("%s: templates include or extend each other in a loop" % name)
        if os.path.commonpath((self.directory, path)) != self.directory:
            raise TemplateError("%s: outside the template directory" % name)
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
            deps.append((path, os.stat(path).st_mtime_ns))
        except OSError:
            raise TemplateError("template %r not found in %s" % (name, self.directory)) from None
        src = _INCLUDE.sub(lambda m: _BLOCK.sub("", self._source(m.group(1), deps, depth + 1)), src)
        m = _EXTENDS.match(src)
        if m:
            src = _fill(self._source(m.group(1), deps, depth + 1), _blocks(src, name))
        else:
            _blocks(src, name)  # check that the blocks balance
        return src

    def get(self, name):
        """-> the compiled render(**values) function for a template file"""
        hit = self._cache.get(name)
        if hit is not None and not self.reload:
            return hit[0]
        if hit is not None:
            try:
                if all(os.stat(p).st_mtime_ns == t for p, t in hit[1]):
                    return hit[0]
            except OSError:
                pass
        deps = []
        render = template(_BLOCK.sub("", self._source(name, deps)), name)
        self._cache[name] = (render, deps)
        return render

    def render(self, name, /, **values):
        return self.get(name)(**values)
