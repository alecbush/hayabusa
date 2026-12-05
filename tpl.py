"""Tiny template engine: compiles a template to Python code once.
{{ expr }} escaped output, {{! expr }} raw output, {% for/if/elif/else/end %} blocks.
Templates are trusted code (they run through exec); never build one from user input."""
import re
from html import escape

_split = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})", re.S).split


def _e(v):
    return str(v) if type(v) is int else escape(str(v))


def template(src):
    lines, ind = ["_o = []", "_a = _o.append"], 0
    for tok in _split(src):
        pad = " " * ind
        if tok.startswith("{{"):
            x = tok[2:-2].strip()
            lines.append(pad + ("_a(str(%s))" % x[1:] if x[0] == "!" else "_a(_e(%s))" % x))
        elif tok.startswith("{%"):
            s = tok[2:-2].strip()
            if s.startswith("end"):
                ind -= 1
            elif s == "else" or s.startswith("elif "):
                lines.append(" " * (ind - 1) + s + ":")
            else:
                lines.append(pad + s + ":")
                ind += 1
        elif tok:
            lines.append(pad + "_a(%r)" % tok)
    code = compile("\n".join(lines), "<template>", "exec")

    def render(**ctx):
        ctx["_e"] = _e
        exec(code, ctx)
        return "".join(ctx["_o"])
    return render
