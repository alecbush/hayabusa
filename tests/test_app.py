"""Framework features above the HTTP core: templates, static files, cookies, middleware, @threaded
handlers, the worker watchdog, fork-safe database connections, the project scaffold.
Runs on Linux, macOS and Windows:   python tests/test_app.py"""
import html
import http.client
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

if __package__:
    from ._child import child_process
else:
    from _child import child_process

from hayabusa import Hayabusa, HTTPException, cli, threaded
from hayabusa.db import Database, DbError, Unavailable
from hayabusa import middleware as mw
from hayabusa.templates import TemplateError, Templates, template

WIN = os.name == "nt"


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        write(self.dir, "base.html", "<title>{% block title %}Site{% endblock %}</title>"
                                     "<main>{% block main %}<p>{% block inner %}in{% endblock %}</p>{% endblock %}</main>")
        write(self.dir, "nav.html", "<nav>{{ user }}</nav>")
        write(self.dir, "page.html", '{% extends "base.html" %}{% block title %}{{ title }}{% endblock %}'
                                     '{% block inner %}{% include "nav.html" %}{% for x in xs %}{{ x }},{% end %}{% endblock %}')
        write(self.dir, "sub.html", '{% extends "page.html" %}{% block main %}replaced{% endblock %}')
        self.t = Templates(self.dir)

    def test_escaping_and_raw(self):
        r = template("{{ a }}|{{! a }}|{{ n }}|{% if n > 1 %}big{% else %}small{% end %}")
        self.assertEqual(r(a="<b>&\"'", n=2), "&lt;b&gt;&amp;&quot;&#x27;|<b>&\"'|2|big")

    def test_json_filter(self):
        r = template("<script>var d = {{ d | json }};</script>")
        out = r(d={"s": "</script><!--&", "n": [1, None], "u": "\u2028é"})
        self.assertNotIn("</script><", out[:-9])
        self.assertEqual(out, '<script>var d = {"s": "\\u003c/script\\u003e\\u003c!--\\u0026", '
                              '"n": [1, null], "u": "\\u2028\\u00e9"};</script>')
        self.assertEqual(template("{{! d|json }}")(d="x"), '"x"')
        self.assertEqual(template("{{ a | b }}")(a=1, b=2), "3")  # any other | is Python's or

    def test_text_and_values_join_into_one_string(self):
        # each run of text and {{ }} is built with one "%s" format: a literal % or %s in the text stays as written
        self.assertEqual(template("100% {{ a }} %s {{! b }}%d")(a="<x>", b="<y>"), "100% &lt;x&gt; %s <y>%d")
        self.assertEqual(template("50% off %s")(), "50% off %s")
        r = template("{{ (a,\n b)[1] }}{% for i in range(3) %}{{ i }},{% end %}{{ 'q\"' + \"'\" }}")
        self.assertEqual(r(a=1, b=2), "20,1,2,q&quot;&#x27;")
        for v in ("a&b<c>d\"e'f", "", "&amp;", 5, 5.5, None, True):
            self.assertEqual(template("{{ v }}")(v=v), html.escape(str(v)))

    def test_inheritance_blocks_and_include(self):
        self.assertEqual(self.t.render("base.html"), "<title>Site</title><main><p>in</p></main>")
        self.assertEqual(self.t.render("page.html", title="T<", user="ann", xs=[1, 2]),
                         "<title>T&lt;</title><main><p><nav>ann</nav>1,2,</p></main>")
        self.assertEqual(self.t.render("sub.html", title="T"), "<title>T</title><main>replaced</main>")

    def test_name_is_a_usable_variable(self):
        write(self.dir, "n.html", "{{ name }}")
        self.assertEqual(self.t.render("n.html", name="x"), "x")

    def test_errors(self):
        for src in ("{% if x %}", "{% end %}", "{% else %}", "{{ 1 + }}"):
            with self.assertRaises(TemplateError, msg=src):
                template(src)
        write(self.dir, "loop.html", '{% include "loop.html" %}')
        write(self.dir, "open.html", "{% block a %}")
        write(self.dir, "esc.html", '{% include "../secret" %}')
        for name in ("missing.html", "loop.html", "open.html", "esc.html", "../x"):
            with self.assertRaises(TemplateError, msg=name):
                self.t.render(name)

    def test_reload_follows_parents(self):
        t = Templates(self.dir, reload=True)
        self.assertIn("<title>Site</title>", self.t.render("base.html"))
        self.assertIn("<title>Site</title>", t.render("base.html"))
        self.assertIn("<main>replaced</main>", t.render("sub.html", title="T"))
        path = write(self.dir, "base.html", "<h1>{% block title %}{% endblock %}</h1>{% block main %}{% endblock %}")
        os.utime(path, ns=(time.time_ns() + 10 ** 9,) * 2)
        self.assertEqual(t.render("sub.html", title="T"), "<h1>T</h1>replaced")
        self.assertIn("<title>Site</title>", self.t.render("base.html"))  # reload off: compiled once


class EscapeTests(unittest.TestCase):
    """the Rust core's escape() must give the same text as the Python _e for every value"""

    def test_core_equals_python(self):
        import enum
        import random

        from hayabusa import templates
        if templates._e_native is None:
            self.skipTest("hayabusa-core is not installed or HAYABUSA_CORE=0")

        class Color(enum.IntEnum):
            RED = 1

        class Loud(str):
            def __str__(self):
                return "<LOUD>"

        class Obj:
            def __str__(self):
                return "<obj & 'x'>"

        values = [0, -5, 10 ** 30, True, None, 1.5, float("nan"), Color.RED, Loud("q"), Obj(), b"b<", [1, "<"],
                  "", "plain", "a&b", "<>", '"', "'", "&amp;", "é<ü", "日本&語", "\U0001f600<", "a\ud800<", "\ud800",
                  "x" * 10000 + "<", "&" * 1000]
        rnd = random.Random(2)
        alphabet = "ab&<>\"' é日\U0001f600"
        values += ["".join(rnd.choice(alphabet) for _ in range(rnd.randrange(40))) for _ in range(500)]
        for v in values:
            self.assertEqual(templates._e_native(v), templates._e(v), repr(v))


class AppTests(unittest.TestCase):
    """in-process, through app.request()"""

    def test_redirect_encodes_non_ascii(self):
        app = Hayabusa()
        app.get("/old/*", lambda c: c.redirect("/new/" + c.req.path[5:]))
        st, h, _ = app.request("/old/%F0%9F%98%80/caf%C3%A9")  # a 500 (UnicodeEncodeError) before
        self.assertEqual((st, h["location"]), (302, "/new/%F0%9F%98%80/caf%C3%A9"))
        app.get("/r", lambda c: c.redirect("https://example.com/a%20b?q=1&r=%2F#top"))
        self.assertEqual(app.request("/r")[1]["location"], "https://example.com/a%20b?q=1&r=%2F#top")  # unchanged

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        write(self.dir, "templates/hello.html", "<p>{{ name }} {{ status }}</p>")
        write(self.dir, "static/app.css", "body{}")
        write(self.dir, "static/sub/a.txt", "A")
        write(self.dir, "static/.env", "SECRET")
        write(self.dir, "static/big.bin", "x" * (5 << 20))
        write(self.dir, "static/mid.txt", "".join(chr(97 + i % 26) for i in range(300_000)))
        write(self.dir, "secret.txt", "TOP")
        self.app = Hayabusa(root=self.dir)
        self.app.static("/static", "static")

    def test_render(self):
        @self.app.get("/hello")
        def hello(c):
            c.status(201)
            return c.render("hello.html", name="<x>", status="ok")
        st, h, b = self.app.request("/hello")
        self.assertEqual((st, h["content-type"], b), (201, "text/html; charset=UTF-8", b"<p>&lt;x&gt; ok</p>"))

    def test_stale_queued_request_is_shed(self):
        ran = []
        self.app.get("/t", threaded(lambda c: ran.append(1) or c.text("x")))
        self.assertEqual(self.app.request("/t")[0], 200)
        self.app._queue_timeout = -1  # as if it had waited too long for a pool thread
        st, h, _ = self.app.request("/t")
        self.assertEqual((st, h["retry-after"], len(ran)), (503, "5", 1))

    def test_debug_shows_tracebacks_only_when_on(self):
        for debug, shown in ((False, False), (True, True)):
            app = Hayabusa(debug=debug)
            app.get("/boom", lambda c: 1 / 0)
            st, _, b = app.request("/boom")
            self.assertEqual((st, b"ZeroDivisionError" in b), (500, shown))

    def test_root_defaults_to_the_calling_file(self):
        self.assertEqual(Hayabusa().root, os.path.dirname(os.path.abspath(__file__)))

    def test_static(self):
        st, h, b = self.app.request("/static/app.css")
        self.assertEqual((st, b, h["content-type"]), (200, b"body{}", "text/css; charset=UTF-8"))
        self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertIn("max-age=3600", h["cache-control"])
        st, _, b = self.app.request("/static/app.css", headers={"If-None-Match": h["etag"]})
        self.assertEqual((st, b), (304, b""))
        st, h2, b = self.app.request("/static/app.css", method="HEAD")
        self.assertEqual((st, h2["content-length"], b), (200, "6", b""))
        self.assertEqual(self.app.request("/static/sub/a.txt")[2], b"A")
        mid = "".join(chr(97 + i % 26) for i in range(300_000)).encode()
        import hayabusa.server as srv
        c = srv.Context(srv.Req("GET", "/static/mid.txt", "", b"GET /static/mid.txt HTTP/1.1\r\nHost: t", b"", {}), self.app)
        self.assertIsInstance(self.app._dispatch(b"GET", b"/static/mid.txt")[0](c)[1], srv._Sized)  # above 256 KB: streamed
        self.assertEqual(self.app.request("/static/mid.txt")[2], mid)
        st, h, b = self.app.request("/static/mid.txt", headers={"Range": "bytes=299990-"})
        self.assertEqual((st, h["content-range"], b), (206, "bytes 299990-299999/300000", mid[299990:]))
        st, h, b = self.app.request("/static/mid.txt", headers={"Range": "bytes=5-9"})  # one piece, read inline
        self.assertEqual((st, h["content-length"], b), (206, "5", mid[5:10]))
        st, h, b = self.app.request("/static/big.bin")  # streamed, but with its exact length
        self.assertEqual((st, h.get("transfer-encoding"), h["content-length"]), (200, None, str(5 << 20)))
        self.assertEqual(b, b"x" * (5 << 20))
        for bad in ("/static/", "/static/nope", "/static/sub", "/static/.env", "/static/../secret.txt",
                    "/static/%2e%2e/secret.txt", "/static/sub/../../secret.txt",
                    "/static//etc/passwd", "/static/..%5csecret.txt"):
            self.assertEqual(self.app.request(bad)[0], 404, bad)
        self.assertEqual(self.app.request("/static/a%00b")[0], 400)  # a decoded control character
        for bad in ("/static/sub\\a.txt", "/static/sub%5Ca.txt", "/static/sub%5ca.txt"):  # past /static/sub/* middleware
            self.assertEqual(self.app.request(bad)[0], 404, bad)

    def test_static_middleware_cannot_be_passed_with_extra_slashes(self):
        write(self.dir, "static/docs/private/x.txt", "SECRET")
        for pat in ("/static/docs/private/*", "/static/app.css"):
            self.app.use(pat, lambda c, next: c.text("denied", 401))
        for path in ("/static/docs/private/x.txt", "/static/app.css"):
            self.assertEqual(self.app.request(path)[0], 401, path)
        for path in ("/static/docs//private/x.txt", "/static/docs/%2Fprivate/x.txt", "/static/app.css/", "/static/app.css%2F"):
            self.assertEqual(self.app.request(path)[0], 404, path)

    def test_static_case_must_match_on_disk(self):
        """on a filesystem that ignores case, /static/SUB/a.txt would find sub/a.txt past /static/sub/* middleware"""
        import hayabusa.server as srv
        root = os.path.join(self.dir, "static")
        self.assertTrue(srv._exact_case(root, "sub/a.txt"))
        self.assertFalse(srv._exact_case(root, "SUB/a.txt"))
        self.assertFalse(srv._exact_case(root, "sub/A.txt"))
        self.assertFalse(srv._exact_case(root, "nope/a.txt"))
        self.assertEqual(srv._ignores_case(root), os.path.exists(os.path.join(root, "SUB")))
        orig = srv._ignores_case
        srv._ignores_case = lambda r: True  # as on macOS and Windows
        try:
            app = Hayabusa(root=self.dir)
            app.use("/s/sub/*", lambda c, next: c.text("denied", 401))
            app.static("/s", "static")
            self.assertEqual(app.request("/s/sub/a.txt")[0], 401)
            self.assertEqual(app.request("/s/app.css")[2], b"body{}")  # exact case still served
            if os.path.exists(os.path.join(root, "SUB")):
                self.assertEqual(app.request("/s/SUB/a.txt")[0], 404)
        finally:
            srv._ignores_case = orig

    def test_static_last_modified(self):
        path = os.path.join(self.dir, "static", "app.css")
        os.utime(path, (1700000000, 1700000000))
        get = lambda **h: self.app.request("/static/app.css", headers=h)
        st, h, b = get()
        lastmod = "Tue, 14 Nov 2023 22:13:20 GMT"
        self.assertEqual((st, h["last-modified"]), (200, lastmod))
        for ims, want in ((lastmod, 304), ("Wed, 15 Nov 2023 00:00:00 GMT", 304),
                          ("Tue, 14 Nov 2023 22:13:19 GMT", 200), ("garbage", 200), ("", 200),
                          ("Tue, 14 Nov 99999999999 22:13:20 GMT", 200)):
            self.assertEqual(get(**{"If-Modified-Since": ims})[0], want, ims)
        self.assertEqual(get(**{"If-Modified-Since": lastmod, "If-None-Match": '"other"'})[0], 200)  # ETag wins
        self.assertEqual(get(Range="bytes=0-0", **{"If-Range": lastmod})[:3:2], (206, b"b"))
        self.assertEqual(get(Range="bytes=0-0", **{"If-Range": "Tue, 14 Nov 2023 22:13:19 GMT"})[0], 200)

    def test_static_precompressed(self):
        import gzip
        css = os.path.join(self.dir, "static", "app.css")
        with open(css + ".gz", "wb") as fh:
            fh.write(gzip.compress(b"body{}"))
        get = lambda ae, **h: self.app.request("/static/app.css", headers={"Accept-Encoding": ae, **h})
        st, h, b = get("br, gzip")
        self.assertEqual((st, h["content-encoding"], h["vary"], h["content-type"], gzip.decompress(b)),
                         (200, "gzip", "Accept-Encoding", "text/css; charset=UTF-8", b"body{}"))
        gz_etag = h["etag"]
        self.assertTrue(gz_etag.endswith('-gz"'))
        self.assertEqual(get("gzip", **{"If-None-Match": gz_etag})[0], 304)
        for ae in ("", "br", "gzip;q=0", "*;q=0", "gzip;q=0, *", "gzip;q=x"):  # no gzip: plain file, still Vary
            st, h, b = get(ae)
            self.assertEqual((st, b, "content-encoding" in h, h["vary"]), (200, b"body{}", False, "Accept-Encoding"), ae)
            self.assertNotEqual(h["etag"], gz_etag)
        for ae in ("x-gzip", "*", "GZIP;q=0.5", "deflate, *;q=0.1"):
            self.assertEqual(get(ae)[1].get("content-encoding"), "gzip", ae)
        st, h, b = get("gzip", Range="bytes=0-1")  # ranges apply to the compressed bytes
        self.assertEqual((st, h["content-encoding"], b), (206, "gzip", gzip.compress(b"body{}")[:2]))
        os.utime(css + ".gz", (1, 1))  # stale: older than the file, so ignored
        st, h, b = get("gzip")
        self.assertEqual((b, "content-encoding" in h, h["vary"]), (b"body{}", False, "Accept-Encoding"))
        self.assertNotIn("vary", self.app.request("/static/sub/a.txt", headers={"Accept-Encoding": "gzip"})[1])
        os.symlink(os.path.join(self.dir, "secret.txt"), os.path.join(self.dir, "static", "sub", "a.txt.gz"))
        st, h, b = self.app.request("/static/sub/a.txt", headers={"Accept-Encoding": "gzip"})  # escapes the root
        self.assertEqual((b, "content-encoding" in h), (b"A", False))

    def test_static_precompressed_brotli(self):
        import gzip
        css = os.path.join(self.dir, "static", "app.css")
        for ext, data in ((".gz", gzip.compress(b"body{}")), (".br", b"BROTLI-BYTES")):  # content is opaque to us
            with open(css + ext, "wb") as fh:
                fh.write(data)
        enc = lambda ae: self.app.request("/static/app.css", headers={"Accept-Encoding": ae})[1].get("content-encoding")
        for ae, want in (("gzip, deflate, br", "br"), ("br", "br"), ("*", "br"), ("gzip", "gzip"),
                         ("br;q=0.5, gzip", "gzip"), ("br, gzip;q=0.9", "br"), ("br;q=0, *", "gzip"), ("", None)):
            self.assertEqual(enc(ae), want, ae)
        st, h, b = self.app.request("/static/app.css", headers={"Accept-Encoding": "br"})
        self.assertEqual((b, h["vary"], h["content-type"]), (b"BROTLI-BYTES", "Accept-Encoding", "text/css; charset=UTF-8"))
        self.assertTrue(h["etag"].endswith('-br"'))
        os.utime(css + ".br", (1, 1))  # stale .br: fall back to the .gz
        self.assertEqual(enc("br, gzip"), "gzip")
        self.assertEqual(enc("br"), None)
        os.remove(css + ".gz")
        os.utime(css + ".br", None)  # only a .br: gzip-only clients get the plain file
        self.assertEqual((enc("gzip"), enc("br")), (None, "br"))

    def test_static_directory_index(self):
        write(self.dir, "static/index.html", "<p>root</p>")
        write(self.dir, "static/docs/index.html", "<p>docs</p>")
        os.makedirs(os.path.join(self.dir, "static", "empty"))
        for path, body in (("/static/", b"<p>root</p>"), ("/static/docs/", b"<p>docs</p>")):
            st, h, b = self.app.request(path)
            self.assertEqual((st, b, h["content-type"]), (200, body, "text/html; charset=UTF-8"), path)
        for path, loc in (("/static", "/static/"), ("/static/docs", "/static/docs/"),
                          ("/static/docs?x=1", "/static/docs/?x=1")):
            st, h, _ = self.app.request(path)
            self.assertEqual((st, h["location"]), (301, loc), path)
        for bad in ("/static/empty", "/static/empty/", "/static/sub/", "/static/.git/"):  # no index.html: no listing
            self.assertEqual(self.app.request(bad)[0], 404, bad)
        os.symlink(os.path.join(self.dir, "secret.txt"), os.path.join(self.dir, "static", "empty", "index.html"))
        self.assertEqual(self.app.request("/static/empty/")[0], 404)  # index.html that leaves the root
        app = Hayabusa(root=self.dir)
        app.static("/", "static")
        self.assertEqual(app.request("/")[2], b"<p>root</p>")
        self.assertEqual(app.request("/docs")[1]["location"], "/docs/")
        self.assertEqual(app.request("//docs")[0], 404)  # never a "//host" redirect

    def test_static_if_none_match_forms(self):
        etag = self.app.request("/static/app.css")[1]["etag"]
        for inm, want in ((etag, 304), ('"a", %s, "b"' % etag, 304), ("W/" + etag, 304), ("*", 304),
                          ('"a","b"', 200), ("W/\"other\"", 200), (etag[:-1], 200)):
            self.assertEqual(self.app.request("/static/app.css", headers={"If-None-Match": inm})[0], want, inm)
        self.assertEqual(self.app.request("/static/app.css", headers={"Range": "bytes=0-0", "If-Range": "W/" + etag})[0],
                         200)  # If-Range needs a strong match

    def test_static_streamed_length_and_truncation(self):
        st, h, b = self.app.request("/static/big.bin", method="HEAD")
        self.assertEqual((st, h["content-length"], h.get("transfer-encoding"), b), (200, str(5 << 20), None, b""))
        # a file that shrinks mid-send must fail (the server then drops the connection), never send a short body
        import hayabusa.server as srv
        path = os.path.join(self.dir, "static", "big.bin")
        c = srv.Context(srv.Req("GET", "/static/big.bin", "", b"GET /static/big.bin HTTP/1.1\r\nHost: t", b"", {}),
                        self.app)
        _, body, _ = self.app._dispatch(b"GET", b"/static/big.bin")[0](c)
        it = iter(body)
        next(it)
        os.truncate(path, 1 << 20)
        with self.assertRaises(OSError):
            for _ in it:
                pass

    def test_static_immutable_and_fallback(self):
        write(self.dir, "dist/index.html", "<p>app</p>")
        write(self.dir, "dist/assets/app.3f9a1c.js", "x()")
        app = Hayabusa(root=self.dir)
        app.static("/", "dist", immutable=True, fallback="index.html")
        st, h, b = app.request("/assets/app.3f9a1c.js")
        self.assertEqual((st, h["cache-control"], h["content-type"]),
                         (200, "public, max-age=31536000, immutable", "text/javascript; charset=UTF-8"))
        for path in ("/", "/index.html", "/settings/profile", "/settings/"):  # HTML and client routes: revalidated
            st, h, b = app.request(path)
            self.assertEqual((st, b, h["cache-control"]), (200, b"<p>app</p>", "no-cache"), path)
        for path in ("/assets/missing.js", "/favicon.ico", "/.env"):  # a missing asset is still a 404
            self.assertEqual(app.request(path)[0], 404, path)
        self.assertEqual(self.app.request("/static/nope")[0], 404)  # no fallback unless asked
        self.assertIn("max-age=3600", self.app.request("/static/app.css")[1]["cache-control"])
        app = Hayabusa(root=self.dir)
        app.static("/", "dist", fallback="missing.html")
        self.assertEqual(app.request("/settings")[0], 404)

    def test_static_resolution_cache(self):
        import gzip
        import hayabusa.server as srv
        path = os.path.join(self.dir, "static", "app.css")
        self.assertEqual(self.app.request("/static/app.css")[2], b"body{}")
        write(self.dir, "static/app.css", "body{color:red}")  # contents are read fresh, never cached
        self.assertEqual(self.app.request("/static/app.css")[2], b"body{color:red}")
        os.remove(path)  # a removed file is a 404 at once, then the path is forgotten
        self.assertEqual(self.app.request("/static/app.css")[0], 404)
        write(self.dir, "static/app.css", "body{}")
        self.assertEqual(self.app.request("/static/app.css")[0], 200)
        with open(path + ".gz", "wb") as fh:  # a new sibling shows up once the cached entry expires (1 s)
            fh.write(gzip.compress(b"body{}"))
        gz = lambda: self.app.request("/static/app.css", headers={"Accept-Encoding": "gzip"})[1].get("content-encoding")
        self.assertIsNone(gz())
        real = time.monotonic
        srv.time.monotonic = lambda: real() + 2
        try:
            self.assertEqual(gz(), "gzip")
        finally:
            srv.time.monotonic = real

    def test_static_mime_table(self):
        import mimetypes
        for name, want in (("a.js", "text/javascript; charset=UTF-8"), ("a.mjs", "text/javascript; charset=UTF-8"),
                           ("a.WASM", "application/wasm"), ("a.webmanifest", "application/manifest+json; charset=UTF-8"),
                           ("a.avif", "image/avif"), ("a.woff2", "font/woff2"), ("a.svg", "image/svg+xml"),
                           ("a.unknownext", "application/octet-stream")):
            write(self.dir, "static/" + name, "x")
            self.assertEqual(self.app.request("/static/" + name)[1]["content-type"], want, name)
        old = mimetypes.guess_type
        mimetypes.guess_type = lambda *a, **k: ("text/plain", None)  # a broken OS registry
        try:
            self.assertEqual(self.app.request("/static/a.js")[1]["content-type"], "text/javascript; charset=UTF-8")
        finally:
            mimetypes.guess_type = old

    def test_static_ranges(self):
        write(self.dir, "static/r.txt", "0123456789")
        get = lambda rng, **h: self.app.request("/static/r.txt", headers={"Range": rng, **h})
        st, h, b = get("bytes=2-5")
        self.assertEqual((st, b, h["content-range"], h["content-length"]), (206, b"2345", "bytes 2-5/10", "4"))
        self.assertEqual(h["accept-ranges"], "bytes")
        for rng, body, cr in (("bytes=7-", b"789", "7-9"), ("bytes=-3", b"789", "7-9"),
                              ("bytes=8-99", b"89", "8-9"), ("bytes=-50", b"0123456789", "0-9")):
            st, h, b = get(rng)
            self.assertEqual((st, b, h["content-range"]), (206, body, "bytes %s/10" % cr), rng)
        for rng in ("bytes=10-", "bytes=-0", "bytes=99-100"):
            st, h, b = get(rng)
            self.assertEqual((st, h["content-range"], b), (416, "bytes */10", b""), rng)
        for rng in ("bytes=5-2", "bytes=-", "items=0-1", "bytes=x-1", "bytes=0-1,5-2", "bytes=0-9,0-9",
                    "bytes=" + ",".join("%d-%d" % (i, i) for i in range(10)) + ",0-0" * 7):  # ignored: whole file
            st, h, b = get(rng)
            self.assertEqual((st, b, "content-range" in h), (200, b"0123456789", False), rng)
        st, h, b = get("bytes=0-1, 7-, 99-")  # two satisfiable, one past the end (dropped)
        ctype, _, boundary = h["content-type"].partition("; boundary=")
        self.assertEqual((st, ctype, "content-range" in h, h["content-length"]),
                         (206, "multipart/byteranges", False, str(len(b))))
        self.assertEqual(b, ("--{0}\r\nContent-Type: text/plain; charset=UTF-8\r\nContent-Range: bytes 0-1/10\r\n\r\n01"
                             "\r\n--{0}\r\nContent-Type: text/plain; charset=UTF-8\r\nContent-Range: bytes 7-9/10\r\n\r\n789"
                             "\r\n--{0}--\r\n").format(boundary).encode())
        st, h, b = get("bytes=0-0,1-1,-1")
        self.assertEqual((st, b.count(b"Content-Range"), b"bytes 9-9/10" in b), (206, 3, True))
        self.assertEqual(get("bytes=0-1, 4-5", Range="bytes=0-0, 99-")[:3:2], (206, b"0"))  # one left: plain 206
        self.assertEqual(get("bytes=50-60, 99-")[0], 416)
        st, h, b = self.app.request("/static/big.bin", headers={"Range": "bytes=0-0,-%d" % (5 << 20)})
        self.assertEqual(st, 200)  # overlapping, more than the file: whole file
        st, h, b = self.app.request("/static/big.bin", headers={"Range": "bytes=0-9,10-"})  # streamed
        self.assertEqual((st, h.get("transfer-encoding"), h["content-length"]), (206, None, str(len(b))))
        self.assertEqual(b.count(b"x"), 5 << 20)
        etag = self.app.request("/static/r.txt")[1]["etag"]
        self.assertEqual(get("bytes=0-0", **{"If-Range": etag})[:3:2], (206, b"0"))
        self.assertEqual(get("bytes=0-0", **{"If-Range": '"stale"'})[:3:2], (200, b"0123456789"))
        st, h, b = self.app.request("/static/r.txt", method="HEAD", headers={"Range": "bytes=0-3"})
        self.assertEqual((st, h["content-length"], b), (206, "4", b""))
        st, h, b = self.app.request("/static/big.bin", headers={"Range": "bytes=1-%d" % (5 << 20)})  # streamed
        self.assertEqual((st, h["content-range"], h["content-length"], b), (206, "bytes 1-5242879/5242880",
                                                                          str((5 << 20) - 1), b"x" * ((5 << 20) - 1)))

    def test_cookies(self):
        @self.app.get("/c")
        def c_(c):
            c.cookie("a", "1", max_age=60, secure=True)
            c.cookie("gone", "", max_age=0, http_only=False, same_site=None)
            return c.json(c.req.cookie())
        st, h, b = self.app.request("/c", headers={"Cookie": 'x=1; y="two"; bad; z=a=b'})
        self.assertEqual(b, b'{"x":"1","y":"two","z":"a=b"}')
        raw = self.app.request("/c")
        self.assertEqual(raw[0], 200)

        @self.app.get("/bad")
        def bad(c):
            c.cookie("a", "x; Path=/evil")
            return c.text("no")
        self.assertEqual(self.app.request("/bad")[0], 500)

        @self.app.get("/attr")
        def attr(c):
            c.cookie("a", "1", path=c.req.query("p"))
            return c.text("no")
        self.assertEqual(self.app.request("/attr?p=/;%20Domain=evil.example;%20SameSite=None")[0], 500)
        self.assertEqual(self.app.request("/attr?p=/app")[0], 200)

    def test_secure_headers_cover_errors(self):
        self.app.use(mw.secure_headers(csp="default-src 'self'"))
        st, h, _ = self.app.request("/nope")
        self.assertEqual((st, h["x-frame-options"], h["content-security-policy"]), (404, "DENY", "default-src 'self'"))
        self.assertIn("max-age", h["strict-transport-security"])
        self.app.get("/sh", lambda c: c.text("x", headers={"X-Extra": "1"}))
        for _ in range(2):  # the prebuilt lines are copied, not shared between requests
            st, h, _ = self.app.request("/sh")
            self.assertEqual((st, h["x-content-type-options"], h["x-extra"]), (200, "nosniff", "1"))
        with self.assertRaises(ValueError):  # checked when the middleware is made, not on every request
            mw.secure_headers(csp="default-src 'self'\r\nSet-Cookie: x=1")

    def test_cors(self):
        self.app.use("/api/*", mw.cors(origins=["https://a.example"], credentials=True))
        self.app.get("/api/x", lambda c: c.text("x"))
        st, h, _ = self.app.request("/api/x", headers={"Origin": "https://a.example"})
        self.assertEqual((st, h["access-control-allow-origin"], h["access-control-allow-credentials"], h["vary"]),
                         (200, "https://a.example", "true", "Origin"))
        st, h, _ = self.app.request("/api/x", headers={"Origin": "https://evil.example"})
        self.assertEqual((st, "access-control-allow-origin" in h, h["vary"]), (200, False, "Origin"))
        self.assertEqual(self.app.request("/api/x")[1]["vary"], "Origin")  # a cache may keep this answer too
        st, h, b = self.app.request("/api/x", method="OPTIONS", headers={
            "Origin": "https://a.example", "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "x-token"})
        self.assertEqual((st, b, h["access-control-allow-headers"]), (204, b"", "x-token"))
        self.assertIn("PUT", h["access-control-allow-methods"])
        with self.assertRaises(ValueError):
            mw.cors(credentials=True)

    def test_csrf(self):
        self.app.use(mw.csrf(origins=["https://admin.example"]))
        self.app.post("/p", lambda c: c.text("done"))
        self.app.get("/p", lambda c: c.text("read"))
        post = lambda **h: self.app.request("/p", method="POST", headers=h)[0]  # noqa: E731
        self.assertEqual(post(), 200)                                          # curl, server-to-server
        self.assertEqual(post(**{"Sec-Fetch-Site": "same-origin"}), 200)
        self.assertEqual(post(**{"Sec-Fetch-Site": "none"}), 200)
        self.assertEqual(post(**{"Sec-Fetch-Site": "cross-site"}), 403)
        self.assertEqual(post(**{"Sec-Fetch-Site": "same-site"}), 403)       # a sibling subdomain is not us
        self.assertEqual(post(Origin="http://test"), 200)                      # app.request() sends Host: test
        self.assertEqual(post(Origin="https://evil.example"), 403)
        self.assertEqual(post(Origin="null"), 403)
        self.assertEqual(post(Origin="https://admin.example", **{"Sec-Fetch-Site": "cross-site"}), 200)
        self.assertEqual(self.app.request("/p", headers={"Sec-Fetch-Site": "cross-site"})[0], 200)  # GET is safe
        self.app.query("/p", lambda c: c.text("found"))
        self.assertEqual(self.app.request("/p", method="QUERY", headers={"Sec-Fetch-Site": "cross-site"})[0], 200)

    def test_one_origin_given_as_a_string_is_matched_whole(self):
        self.app.use(mw.csrf(origins="https://admin.example.com"))
        self.app.use("/api/*", mw.cors(origins="https://app.example.com", credentials=True))
        self.app.post("/p", lambda c: c.text("done"))
        self.app.get("/api/x", lambda c: c.text("x"))
        cross = {"Sec-Fetch-Site": "cross-site"}
        self.assertEqual(self.app.request("/p", "POST", {"Origin": "https://admin.example", **cross})[0], 403)
        self.assertEqual(self.app.request("/p", "POST", {"Origin": "https://admin.example.com", **cross})[0], 200)
        h = self.app.request("/api/x", headers={"Origin": "https://app.example"})[1]
        self.assertNotIn("access-control-allow-origin", h)
        h = self.app.request("/api/x", headers={"Origin": "https://app.example.com"})[1]
        self.assertEqual(h["access-control-allow-origin"], "https://app.example.com")
        from hayabusa import upgradeWebSocket
        self.app.get("/ws", upgradeWebSocket(lambda c: {}, origins="https://app.example.com"))
        ws = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
              "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}
        self.assertEqual(self.app.request("/ws", headers={"Origin": "https://app.example", **ws})[0], 403)
        self.assertEqual(self.app.request("/ws", headers={"Origin": "https://app.example.com", **ws})[0], 101)

    def test_query_method(self):
        self.app.query("/search", lambda c: c.json({"got": c.req.json()}))
        self.app.all("/any", lambda c: c.text(c.req.method))
        st, _, b = self.app.request("/search", method="QUERY", body='{"q": "zig"}',
                                    headers={"Content-Type": "application/json"})
        self.assertEqual((st, b), (200, b'{"got":{"q":"zig"}}'))
        self.assertEqual(self.app.request("/search", method="POST")[0], 404)
        self.assertEqual(self.app.request("/any", method="QUERY")[2], b"QUERY")
        self.app.use(mw.cors())
        _, h, _ = self.app.request("/search", method="OPTIONS", headers={
            "Origin": "https://a.example", "Access-Control-Request-Method": "QUERY"})
        self.assertIn("QUERY", h["access-control-allow-methods"])

    def test_session(self):
        secret = "s" * 32
        self.app.use(mw.session(secret))

        @self.app.get("/login")
        def login(c):
            c.get("session")["uid"] = 7
            return c.text("in")

        @self.app.get("/me")
        def me(c):
            return c.json(c.get("session"))

        @self.app.get("/logout")
        def logout(c):
            c.get("session").clear()
            return c.text("out")
        st, h, _ = self.app.request("/login")
        cookie = h["set-cookie"].split(";")[0]
        self.assertIn("HttpOnly", h["set-cookie"])
        st, h, b = self.app.request("/me", headers={"Cookie": cookie})
        self.assertEqual((b, "set-cookie" in h), (b'{"uid":7}', False))        # unchanged: not re-sent
        name, _, token = cookie.partition("=")
        forged = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
        self.assertEqual(self.app.request("/me", headers={"Cookie": name + "=" + forged})[2], b"{}")
        self.assertEqual(self.app.request("/me", headers={"Cookie": name + "=garbage"})[2], b"{}")
        self.assertIn("Max-Age=0", self.app.request("/logout", headers={"Cookie": cookie})[1]["set-cookie"])
        token = mw.sign(secret.encode(), {"uid": 7})  # a reset link, say: signed with the same secret, but no session
        self.assertEqual(self.app.request("/me", headers={"Cookie": name + "=" + token})[2], b"{}")
        self.assertEqual(mw.unsign(secret.encode(), token), {"uid": 7})
        self.assertIsNone(mw.unsign(b"other" * 8, token))
        self.assertIsNone(mw.unsign(secret.encode(), token, max_age=-1))        # expired
        with self.assertRaises(ValueError):
            mw.session("short")

    def test_session_change_is_kept_when_the_handler_raises(self):
        self.app.use(mw.session("s" * 32))

        @self.app.get("/login")
        def login(c):
            c.get("session")["uid"] = 7
            raise HTTPException(403, "no")
        st, h, _ = self.app.request("/login")
        self.assertEqual(st, 403)
        self.assertIn("session=", h["set-cookie"])

    def test_middleware_pattern_that_could_never_match_is_refused(self):
        for bad in ("/users/:id", "/users/:id/*", "/a/*/b", "/a*"):
            with self.assertRaises(ValueError):  # it used to be accepted and silently never run (an auth check!)
                self.app.use(bad, lambda c, next: next())
        for ok in ("*", "/a", "/a/*"):
            self.app.use(ok, lambda c, next: next())

    def test_form_fields_sent_more_than_once(self):
        self.app.post("/f", lambda c: c.json([c.req.parseBody(), c.req.parseBody(multi=True)]))
        _, _, b = self.app.request("/f", "POST", {"Content-Type": "application/x-www-form-urlencoded"}, "a=1&a=2&b=3")
        self.assertEqual(json.loads(b), [{"a": "2", "b": "3"}, {"a": ["1", "2"], "b": ["3"]}])
        body = "".join('--X\r\nContent-Disposition: form-data; name="a"\r\n\r\n%s\r\n' % v for v in "12") + "--X--\r\n"
        _, _, b = self.app.request("/f", "POST", {"Content-Type": "multipart/form-data; boundary=X"}, body)
        self.assertEqual(json.loads(b), [{"a": "2"}, {"a": ["1", "2"]}])

    def test_form_with_too_many_fields_is_refused(self):
        self.app.post("/f", lambda c: c.json(len(c.req.parseBody(multi=True)["a"])))
        post = lambda n: self.app.request("/f", "POST", {"Content-Type": "application/x-www-form-urlencoded"},  # noqa: E731
                                          "&".join(["a=1"] * n))[::2]
        self.assertEqual(post(10_000), (200, b"10000"))
        self.assertEqual(post(10_001), (413, b"too many form fields"))

    def test_threaded_in_process(self):
        seen = []

        @self.app.use
        def tag(c, next):
            seen.append(threading.current_thread().name)
            return next()

        @self.app.get("/t")
        @threaded
        def t(c):
            return c.json({"q": c.req.query("q")})

        @self.app.get("/ts")
        @threaded
        def ts(c):
            return c.stream(iter(["a", "b"]))

        @self.app.get("/terr")
        @threaded
        def terr(c):
            raise HTTPException(418, "teapot")
        self.assertEqual(self.app.request("/t?q=1")[::2], (200, b'{"q":"1"}'))
        self.assertEqual(self.app.request("/ts")[2], b"1\r\na\r\n1\r\nb\r\n0\r\n\r\n")
        self.assertEqual(self.app.request("/terr")[::2], (418, b"teapot"))
        self.assertEqual(self.app.request("/t", method="HEAD")[2], b"")
        every = Hayabusa(threaded=True)
        every.get("/x", lambda c: c.text("x"))
        self.assertEqual(every.request("/x")[2], b"x")
        self.assertEqual(len(every._pooled), 1)


SERVER = '''
import os, random, sys, time
from hayabusa import Hayabusa, threaded
app = Hayabusa()
app.get("/ping", lambda c: c.text("pong"))
app.get("/pid", lambda c: c.text(str(os.getpid())))

@app.get("/slow")
@threaded
def slow(c):
    time.sleep(float(c.req.query("t")))
    return c.text("slow")

@app.post("/echo")
@threaded
def echo(c):
    return c.body(c.req.body)

@app.get("/tstream")
@threaded
def tstream(c):
    def gen():
        for part in ("a", "b", "c"):
            time.sleep(0.05)
            yield part
    return c.stream(gen())

app.get("/big", lambda c: c.body(b"x" * (8 << 20)))
app.post("/iecho", lambda c: c.body(c.req.body))
app.get("/istream", lambda c: c.stream(iter(("a", "b"))))

# isolation: each echoes the caller's token from query, header and body, and sets it as a header
def iso(c):
    c.header("X-Tok", c.req.header("X-Tok"))
    return c.text("%s|%s|%s" % (c.req.query("tok"), c.req.header("X-Tok"), c.req.text()))
app.post("/iso", iso)

@app.post("/tiso")
@threaded
def tiso(c):
    time.sleep(random.random() / 100)  # shuffle completion order across pool threads
    return iso(c)

@app.post("/siso")
@threaded
def siso(c):
    c.header("X-Tok", c.req.header("X-Tok"))
    tok = "%s|%s|%s" % (c.req.query("tok"), c.req.header("X-Tok"), c.req.text())
    def gen():
        for i in range(0, len(tok), 4):
            time.sleep(random.random() / 200)
            yield tok[i:i + 4]
    return c.stream(gen())

@app.get("/malformed")
def malformed(c):
    return (200, b"two-tuple")

@app.get("/block")
def block(c):
    with open(sys.argv[3], "w") as f:
        f.write(str(os.getpid()))
    time.sleep(600)

if __name__ == "__main__":
    app.listen(port=int(sys.argv[1]), host="127.0.0.1", workers=int(sys.argv[2]), worker_timeout=2, grace=3)
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerTests(unittest.TestCase):
    """a real server in a subprocess, started and stopped the way a deployment does it"""
    env = {}
    workers = 2

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.port = free_port()
        self.mark = os.path.join(self.dir, "blocked.pid")
        script = write(self.dir, "srv.py", SERVER)
        self.err = os.path.join(self.dir, "stderr.log")
        with open(self.err, "wb") as err:
            self.proc = subprocess.Popen([sys.executable, script, str(self.port), str(self.workers), self.mark],
                                         env=dict(os.environ, **self.env), stderr=err,
                                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WIN else 0)
        for _ in range(100):
            try:
                if self.get("/ping")[1] == b"pong":
                    return
            except OSError:
                time.sleep(0.1)
        with open(self.err, errors="replace") as f:
            self.fail("server did not start; it printed:\n" + f.read()[-3000:])

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()

    def get(self, path, timeout=5):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            c.request("GET", path)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def test_threaded_handlers_do_not_block_the_worker(self):
        results, t0 = [], time.time()
        def one():
            try:
                results.append(self.get("/slow?t=1"))
            except Exception as e:  # keep it: a lost request must say why
                results.append(repr(e))
        ts = [threading.Thread(target=one) for _ in range(8)]
        for t in ts:
            t.start()
        time.sleep(0.3)
        t1 = time.time()
        self.assertEqual(self.get("/ping"), (200, b"pong"))          # inline routes stay instant meanwhile
        self.assertLess(time.time() - t1, 0.5)
        for t in ts:
            t.join()
        with open(self.err, errors="replace") as f:
            self.assertEqual(results, [(200, b"slow")] * 8, "the server printed:\n" + f.read()[-3000:])
        self.assertLess(time.time() - t0, 3)                         # 8 x 1 s of sleep, overlapped

    def test_threaded_pipelining_keeps_order(self):
        s = socket.create_connection(("127.0.0.1", self.port))
        s.settimeout(5)
        s.sendall(b"GET /slow?t=0.3 HTTP/1.1\r\nHost: x\r\n\r\nGET /ping HTTP/1.1\r\nHost: x\r\n\r\n"
                  b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nabc"
                  b"GET /tstream HTTP/1.1\r\nHost: x\r\n\r\nGET /ping HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        got = b""
        while True:
            d = s.recv(65536)
            if not d:
                break
            got += d
        s.close()
        bodies = [part.rsplit(b"\r\n\r\n", 1)[-1] for part in got.split(b"HTTP/1.1 200 OK")[1:]]
        self.assertEqual(len(bodies), 5, got)
        self.assertEqual((bodies[0], bodies[1], bodies[2], bodies[4]), (b"slow", b"pong", b"abc", b"pong"))
        self.assertIn(b"1\r\na\r\n1\r\nb\r\n1\r\nc\r\n0\r\n\r\n", got)

    def test_concurrent_clients_never_see_each_others_data(self):
        # 50 clients x 20 keep-alive requests, mixed inline / @threaded / threaded-stream routes
        # across both workers; every response must carry only its own client's token
        bad, errors = [], []

        def client(n):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            try:
                for i in range(20):
                    tok = "c%d-r%d-%s" % (n, i, os.urandom(4).hex())
                    route = ("/iso", "/tiso", "/siso")[(n + i) % 3]
                    c.request("POST", "%s?tok=%s" % (route, tok), body=tok, headers={"X-Tok": tok})
                    r = c.getresponse()
                    got = (r.status, r.getheader("X-Tok"), r.read().decode())
                    if got != (200, tok, "%s|%s|%s" % (tok, tok, tok)):
                        bad.append((route, tok, got))
            except Exception as e:
                errors.append(repr(e))
            finally:
                c.close()
        ts = [threading.Thread(target=client, args=(n,)) for n in range(50)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(bad, [])

    def test_inline_big_response_post_and_stream_on_one_connection(self):
        # inline routes: with hayabusa_core installed these requests take the Rust fast path
        s = socket.create_connection(("127.0.0.1", self.port))
        s.settimeout(10)

        def read(until):
            got = b""
            while not until(got):
                d = s.recv(1 << 20)
                self.assertTrue(d, got[-200:])
                got += d
            return got
        s.sendall(b"GET /big HTTP/1.1\r\nHost: x\r\n\r\n")
        time.sleep(0.3)  # the server fills the socket buffer and has to finish the send later
        got = read(lambda g: len(g) >= (8 << 20) + g.find(b"\r\n\r\n") + 4 > 3)
        self.assertEqual(got.split(b"\r\n\r\n", 1)[1], b"x" * (8 << 20))
        s.sendall(b"POST /iecho HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\n\r\nabc")
        self.assertTrue(read(lambda g: g.endswith(b"\r\n\r\nabc")).startswith(b"HTTP/1.1 200 OK"))
        s.sendall(b"GET /istream HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertIn(b"\r\n\r\n1\r\na\r\n1\r\nb\r\n0\r\n\r\n", read(lambda g: g.endswith(b"0\r\n\r\n")))
        s.sendall(b"GET /ping HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertTrue(read(lambda g: g.endswith(b"pong")).startswith(b"HTTP/1.1 200 OK"))
        s.close()

    def test_malformed_response_costs_one_connection_not_the_worker(self):
        before, deadline = set(), time.time() + 20
        while len(before) < self.workers and time.time() < deadline:  # a few requests need not reach every worker
            before.add(int(self.get("/pid")[1]))
        self.assertEqual(len(before), self.workers)
        for _ in range(4):
            self.assertEqual(self.get("/malformed")[0], 500)
        time.sleep(1.5)  # long enough for the master to have replaced a worker that died
        self.assertLessEqual({int(self.get("/pid")[1]) for _ in range(20)}, before)  # a replacement has a new pid

    def test_client_leaves_while_its_handler_runs(self):
        for _ in range(20):
            s = socket.create_connection(("127.0.0.1", self.port))
            s.sendall(b"GET /slow?t=0.2 HTTP/1.1\r\nHost: x\r\n\r\n")
            s.close()
        time.sleep(0.5)
        self.assertEqual(self.get("/ping"), (200, b"pong"))

    def test_watchdog_replaces_a_hung_worker(self):
        try:
            self.get("/block", timeout=1)
        except OSError:
            pass
        stuck = int(Path(self.mark).read_text())
        deadline = time.time() + (45 if self.env else 10)  # spawned workers re-import the app: slower restart
        while time.time() < deadline:  # the watchdog kills it within worker_timeout (2 s) + a sweep
            time.sleep(0.5)
            try:
                pids = {int(self.get("/pid", timeout=1)[1]) for _ in range(20)}
            except OSError:
                continue  # that connection landed on the stuck worker
            if stuck not in pids and len(pids) == self.workers:
                return
        self.fail("worker %d was not replaced" % stuck)

    def test_graceful_stop(self):
        results = []
        t = threading.Thread(target=lambda: results.append(self.get("/slow?t=1")))
        t.start()
        time.sleep(0.3)
        self.proc.send_signal(signal.CTRL_BREAK_EVENT if WIN else signal.SIGTERM)
        t.join()
        self.assertEqual(results, [(200, b"slow")])                  # the in-flight request finished
        self.assertEqual(self.proc.wait(10), 0)
        with self.assertRaises(OSError):
            self.get("/ping", timeout=1)

    def test_workers_exit_when_the_master_dies(self):
        self.proc.kill()
        self.proc.wait()
        deadline = time.time() + 8
        while time.time() < deadline:
            time.sleep(0.5)
            try:
                self.get("/ping", timeout=1)
            except OSError:
                return
        self.fail("orphaned workers still serve the port")


class SpawnShutdownTests(unittest.TestCase):
    def test_stuck_workers_share_drain_and_reap_deadlines(self):
        from unittest.mock import Mock, patch
        from hayabusa.server import _drain_spawned

        now = 0
        def wait(timeout):
            nonlocal now
            self.assertGreaterEqual(timeout, 0)
            now += timeout

        workers = [Mock() for _ in range(4)]
        for worker in workers:
            worker.join.side_effect = wait
            worker.is_alive.return_value = True
        workers[1].is_alive.return_value = False
        with patch("hayabusa.server.time.monotonic", side_effect=lambda: now):
            _drain_spawned(workers, grace=5)
        self.assertEqual(now, 8)  # grace + 2 seconds for draining, 1 for reaping
        workers[1].kill.assert_not_called()
        for worker in (workers[0], workers[2], workers[3]):
            worker.kill.assert_called_once_with()
            self.assertEqual(worker.join.call_count, 2)


class RelayTests(unittest.TestCase):
    def test_tree_delivers_once_to_every_worker(self):
        from hayabusa.server import _relay_tree, _Hub
        from unittest.mock import Mock
        import select
        for seq in (False, True):
            if seq:
                try:
                    probe = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                except (AttributeError, OSError):
                    continue
                for sock in probe:
                    sock.close()
            links = _relay_tree(9, seq)
            for row in links:
                for sock in row:
                    self.addCleanup(sock.close)
            self.assertEqual(sum(map(len, links)), 16)
            self.assertLessEqual(max(map(len, links)), 3)
            hubs = [_Hub(None, None, (row, seq), 1024) for row in links]
            for hub in hubs:
                hub.publish = Mock(wraps=hub.publish)
            readers = {p.s: (hub, p) for hub in hubs for p in hub.peers}
            for data in ("hello", b"binary"):
                hubs[8].publish("news", data)
            for _ in range(12):
                ready = select.select(list(readers), [], [], 0.1)[0]
                if not ready:
                    break
                for sock in ready:
                    hub, peer = readers[sock]
                    hub.receive(peer)
            for hub in hubs:
                self.assertEqual([call.args for call in hub.publish.call_args_list],
                                 [("news", "hello"), ("news", b"binary")])


class SendQueueTests(unittest.TestCase):
    """a WebSocket / Push queue grows in place (a bytes join copied all of it per frame) and keeps every byte"""

    def test_queue_appends_in_place_and_drops_at_the_cap(self):
        from hayabusa.server import _Conn, _Hub

        class Sock:  # takes 3 bytes of the first send, then nothing
            def __init__(self):
                self.got = b""

            def send(self, data):
                n = 3 if not self.got else 0
                self.got += bytes(data[:n])
                return n

        class Sel:
            def modify(self, *a):
                pass

        hub = _Hub(Sel(), None, None, 100)
        st = _Conn()
        st.s = Sock()
        hub._write(st, b"abcdef")
        hub._write(st, b"ghi")
        q = st.pend
        self.assertEqual((type(q), bytes(q), st.s.got), (bytearray, b"defghi", b"abc"))
        hub._write(st, b"j" * 10)
        self.assertIs(st.pend, q)  # the same buffer, grown in place
        hub._write(st, b"k" * 100)
        self.assertEqual(hub.dead, [st])  # past max_pending: the client is dropped

    def test_repeated_cookie_headers_join_with_semicolons(self):
        from hayabusa.server import Req
        r = Req("GET", "/", "", b"GET / HTTP/1.1\r\nHost: t\r\nCookie: a=1; b=2\r\nCookie: session=xyz\r\nX: 1\r\nX: 2", b"", {})
        self.assertEqual((r.cookie("b"), r.cookie("session"), r.header("x")), ("2", "xyz", "1, 2"))


class AcceptLockTests(unittest.TestCase):
    """spawned workers accept under a shared lock (see server._accept)"""

    def test_accept_under_the_lock(self):
        import multiprocessing
        import socket
        from hayabusa.server import _accept
        ls = socket.socket()
        ls.bind(("127.0.0.1", 0))
        ls.listen(8)
        ls.setblocking(False)
        box = [multiprocessing.get_context("spawn").Lock(), 0.0]
        try:
            self.assertIsNone(_accept(ls, box))  # nothing waiting: None at once, never a blocking accept()
            c = socket.create_connection(ls.getsockname())
            time.sleep(0.1)
            s = _accept(ls, box)
            self.assertIsNotNone(s)
            s.close()
            box[0].acquire()  # as if a worker died holding it
            c2 = socket.create_connection(ls.getsockname())
            time.sleep(0.1)
            logging.getLogger("hayabusa").disabled = True
            try:
                s = _accept(ls, box)  # waits 0.5 s, then accepts without the lock for a minute
            finally:
                logging.getLogger("hayabusa").disabled = False
            self.assertIsNotNone(s)
            self.assertGreater(box[1], time.monotonic() + 50)
            s.close()
            c.close()
            c2.close()
        finally:
            ls.close()


@unittest.skipIf(WIN, "Windows always runs this way")
class SpawnSelectServerTests(ServerTests):
    """the Windows code path (spawned workers sharing one socket, select()), exercised on POSIX"""
    env = {"HAYABUSA_SPAWN": "1", "HAYABUSA_SELECTOR": "select"}


def _seqpacket_refused():
    """a directory whose sitecustomize makes socketpair(SOCK_SEQPACKET) fail as it does on macOS"""
    d = tempfile.mkdtemp()
    write(d, "sitecustomize.py", "import socket\n_sp = socket.socketpair\n"
          "def socketpair(family=socket.AF_UNIX, type=socket.SOCK_STREAM, proto=0):\n"
          "    if type == getattr(socket, 'SOCK_SEQPACKET', None):\n"
          "        raise OSError(43, 'Protocol not supported')\n"
          "    return _sp(family, type, proto)\n"
          "socket.socketpair = socketpair\n")
    return d


@unittest.skipIf(WIN, "Windows never uses SOCK_SEQPACKET")
class NoSeqPacketServerTests(ServerTests):
    """macOS defines SOCK_SEQPACKET but refuses it on Unix sockets: workers must still start and relay"""
    env = {"PYTHONPATH": os.pathsep.join([_seqpacket_refused(), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))])}


class DatabaseForkTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_child_does_not_reuse_the_parents_connection(self):
        path = os.path.join(tempfile.mkdtemp(), "t.db")
        db = Database("sqlite:///" + path)
        db.sql("create table t (x integer)").run()
        mine = db._conn()
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            with child_process():
                ok = db._conn() is not mine and any(c is mine for c in db._inherited)
                db.sql("insert into t values (1)").run()
                os.write(w, b"1" if ok else b"0")
        os.close(w)
        os.waitpid(pid, 0)
        with os.fdopen(r, "rb") as reader:
            self.assertEqual(reader.read(1), b"1")
        self.assertIs(db._conn(), mine)
        self.assertEqual(db.sql("select count(*) from t").scalar(), 1)

    def test_fail_fast_while_the_database_is_down(self):
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg not installed (pip install -r requirements-dev.txt)")
        db = Database("postgresql://u@127.0.0.1:1/x")  # nothing listens on port 1
        with self.assertRaises(Unavailable) as cm:
            db.sql("select 1").run()
        self.assertIsInstance(cm.exception.__cause__, psycopg.OperationalError)
        t0 = time.time()
        with self.assertRaises(DbError):
            db.sql("select 1").run()
        self.assertLess(time.time() - t0, 0.05)


class ScaffoldTests(unittest.TestCase):
    def test_dev_host_defaults_and_overrides(self):
        from unittest.mock import patch

        for host in (None, "", "0.0.0.0", "::1"):
            with self.subTest(host=host), patch.dict(os.environ), patch("signal.signal"), \
                    patch("subprocess.Popen") as start, patch("time.sleep", side_effect=KeyboardInterrupt):
                if host is None:
                    os.environ.pop("HOST", None)
                else:
                    os.environ["HOST"] = host
                cli.dev(__file__)
                env = start.call_args.kwargs["env"]
                self.assertEqual(env["HOST"], host or "127.0.0.1")
                self.assertEqual(env["HAYABUSA_DEBUG"], "1")
                self.assertEqual(os.environ.get("HOST"), host)

    def test_debug_warning_uses_bound_address(self):
        from unittest.mock import patch

        with patch.dict(os.environ, HAYABUSA_SPAWN="1", PORT="3000"), patch("socket.socket") as sock, \
                patch("hayabusa.server._serve_spawn"), patch("hayabusa.server.log.warning") as warn:
            os.environ.pop("HOST", None)
            for debug, host, bound, expected in ((True, "localhost", "127.0.0.1", False),
                                                 (True, "::1", "::1", False),
                                                 (True, "0.0.0.0", "0.0.0.0", True),
                                                 (True, "::", "::", True),
                                                 (False, None, "0.0.0.0", False)):
                with self.subTest(debug=debug, host=host):
                    warn.reset_mock()
                    sock.return_value.getsockname.return_value = (bound, 3000)
                    Hayabusa(debug=debug).listen(host=host, workers=1)
                    sock.return_value.bind.assert_called_with((host or "0.0.0.0", 3000))
                    self.assertEqual(warn.called, expected)

    def test_container_filesystem(self):
        repo = Path(__file__).resolve().parents[1]
        for dockerfile, ignore in (
            (cli.FILES["Dockerfile"], cli.FILES[".dockerignore"]),
            ((repo / "deploy/Dockerfile").read_text(), (repo / ".dockerignore").read_text()),
        ):
            rules = [line for line in ignore.splitlines() if line and not line.startswith("#")]
            self.assertEqual(rules[0], "**")
            self.assertNotIn("COPY --chown=app", dockerfile)
            self.assertNotIn("chown app /app", dockerfile)
            self.assertIn("ENV DATABASE_URL=sqlite:////var/lib/hayabusa/app.db", dockerfile)
            self.assertIn("install -d -o app -m 0700 /var/lib/hayabusa", dockerfile)
            self.assertLess(dockerfile.rindex("COPY "), dockerfile.index("RUN chmod -R u=rwX,go=rX /app"))
            self.assertLess(dockerfile.index("RUN chmod"), dockerfile.index("USER app"))

    def test_new_project_runs(self):
        root = os.path.join(tempfile.mkdtemp(), "mysite")
        cli.new(root)
        for f in ("SKILL.md", "api-core.md", "api-db.md", "api-schema-templates-middleware.md"):  # the agent skill ships in the package and lands in every new project
            self.assertTrue(os.path.getsize(os.path.join(root, ".claude", "skills", "hayabusa", f)) > 1000, f)
        rules = Path(root, ".dockerignore").read_text().splitlines()
        self.assertLessEqual({"!app.py", "!models.py", "!requirements.txt", "!migrations/*.py"}, set(rules))
        for pattern in ("**/.*", "**/*.db*", "**/*.sqlite*", "**/*.key", "**/*.pem", "**/__pycache__"):
            self.assertGreater(rules.index(pattern), max(rules.index("!static/**"), rules.index("!templates/**")))
        self.assertEqual(Path(root, "requirements.txt").read_text().strip(), "hayabusa==" + cli.__version__)
        self.assertIn("os.getenv('PORT'", Path(root, "Dockerfile").read_text())
        code = ("import app, models; from hayabusa.db import migrate; migrate(models.db.models)\n"
                "st, h, b = app.app.request('/notes', method='POST', body='text=hi+%3Cb%3E',"
                " headers={'Content-Type': 'application/x-www-form-urlencoded'})\n"
                "assert (st, h['location']) == (303, '/'), st\n"
                "st, h, b = app.app.request('/')\n"
                "assert st == 200 and b'<li>hi &lt;b&gt;</li>' in b and b'<title>mysite</title>' in b, b\n"
                "assert app.app.request('/static/style.css')[0] == 200\n"
                "assert app.app.request('/healthz')[2] == b'ok'\n"
                "assert 'x-frame-options' in app.app.request('/')[1]\n")
        out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        with self.assertRaises(SystemExit):
            cli.new(root)  # never overwrites

    def test_migration_commands(self):
        root = os.path.join(tempfile.mkdtemp(), "mysite")
        cli.new(root)

        def run(*args, code=0):
            out = subprocess.run([sys.executable, "-m", "hayabusa", *args], cwd=root, capture_output=True, text=True)
            self.assertEqual(out.returncode, code, out.stdout + out.stderr)
            return out.stdout + out.stderr

        self.assertIn("no migration file holds", run("migrate", "check", code=1))
        self.assertIn("0001_initial.py", run("makemigrations"))
        self.assertIn("no changes", run("makemigrations"))
        self.assertIn("not applied", run("migrate", "check", code=1))
        self.assertIn("CREATE TABLE", run("migrate", "--sql"))
        self.assertIn("applied 0001_initial", run("migrate"))
        self.assertIn("up to date", run("migrate", "check"))
        import sqlite3
        db = sqlite3.connect(os.path.join(root, "app.db"))
        try:
            db.execute("ALTER TABLE notes RENAME TO original_notes")
            db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, text VARCHAR(500), created TEXT NOT NULL)")
            self.assertIn("nullable", run("migrate", "check", code=1))
            db.execute("DROP TABLE notes")
            db.execute("ALTER TABLE original_notes RENAME TO notes")
        finally:
            db.close()
        with open(os.path.join(root, "models.py"), "w") as f:   # a lookup table, and notes that point at it
            f.write("from datetime import datetime\n\nfrom hayabusa.db import Database, Model, col\n\n"
                    "db = Database('sqlite:///app.db')\n\n\n"
                    "class Kind(Model):\n    name: str = col(max_length=20)\n\n\n"
                    "class Note(Model):\n    text: str = col(max_length=500)\n"
                    "    created: datetime = col(auto_now_add=True)\n    kind: Kind | None\n\n\n"
                    "db.bind(Kind, Note)\n")
        self.assertIn("0002_kinds.py", run("makemigrations", "kinds"))

        def fill(name, up, pre=""):  # an empty migration, filled in by hand
            self.assertIn(name + ".py", run("makemigrations", "--empty", name[5:]))
            path = os.path.join(root, "migrations", name + ".py")
            with open(path) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text.replace("up = [\n]", pre + "up = [\n%s]" % "".join("    db.RunSQL(%r),\n" % x for x in up)))

        fill("0003_kind_rows", ["INSERT INTO kinds (id, name) VALUES (1, 'memo'), (2, 'todo')",
                                "INSERT INTO notes (text, created, kind_id) VALUES ('n', '2026-01-01', 2)"])
        self.assertIn("applied 0003_kind_rows", run("migrate"))
        fill("0004_retire_todo", ["UPDATE notes SET kind_id = 1 WHERE kind_id = 2", "DELETE FROM kinds WHERE id = 2"],
             pre="pre = [db.SQLCheck('SELECT COUNT(*) FROM kinds WHERE id = 1', 1)]\n\n")
        self.assertIn("UPDATE notes SET kind_id = 1", run("migrate", "--sql"))
        self.assertIn("applied 0004_retire_todo", run("migrate"))
        self.assertIn("no changes", run("makemigrations"))
        self.assertIn("up to date", run("migrate", "check"))
        code = ("import models\n"
                "assert [k.name for k in models.Kind.all()] == ['memo']\n"
                "assert models.Note.get(text='n').kind_id == 1\n")
        out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)


class ChatExampleTests(unittest.TestCase):
    """examples/chat/app.py: sign-in and room access are checked before the WebSocket upgrade"""
    WS = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
          "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}
    FORM = {"Content-Type": "application/x-www-form-urlencoded"}

    @classmethod
    def setUpClass(cls):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "examples", "chat", "app.py")
        spec = importlib.util.spec_from_file_location("chat_example", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.app, cls.mod = mod.app, mod

    def login(self, user, password, headers=None):
        return self.app.request("/login", "POST", dict(self.FORM, **(headers or {})),
                                "user=%s&password=%s" % (user, password))

    def cookie(self, user, password):
        r = self.login(user, password)
        self.assertEqual(r[0], 302)
        return r[1]["set-cookie"].split(";")[0]

    def test_sign_in(self):
        self.assertIn(b"Sign in", self.app.request("/")[2])
        self.assertEqual(self.login("bob", "wrong")[0], 401)
        self.assertEqual(self.login("nobody", "x")[0], 401)
        self.assertEqual(self.login("bob", "bob-demo-pw", {"Origin": "https://evil.example"})[0], 403)
        self.assertIn(b"Sign out", self.app.request("/", headers={"Cookie": self.cookie("bob", "bob-demo-pw")})[2])

    def test_unknown_user_costs_the_same_hash(self):
        calls, real = [], self.mod._hash
        self.mod._hash = lambda pw, salt: calls.append(pw) or real(pw, salt)
        try:
            self.assertEqual(self.login("nobody", "x")[0], 401)
        finally:
            self.mod._hash = real
        self.assertEqual(calls, ["x"])  # skipped once, so the reply time told which names exist

    def test_room_access(self):
        ws = lambda room, **h: self.app.request("/ws/" + room, headers=dict(self.WS, **h))[0]
        self.assertEqual(ws("lobby"), 401)
        self.assertEqual(ws("lobby", Cookie="session=forged.0.sig"), 401)
        bob, ann = self.cookie("bob", "bob-demo-pw"), self.cookie("ann", "ann-demo-pw")
        self.assertEqual(ws("lobby", Cookie=bob), 101)
        self.assertEqual(ws("staff", Cookie=bob), 403)
        self.assertEqual(ws("staff", Cookie=ann), 101)
        self.assertEqual(ws("nope", Cookie=ann), 404)
        self.assertEqual(ws("lobby", Cookie=bob, Origin="https://evil.example"), 403)


if __name__ == "__main__":
    unittest.main()
