"""Server and framework tests: python3 tests/test_server.py   (Postgres tests need the local server on :5433)"""
import os
import signal
import socket
import time
import unittest
from pathlib import Path

if __package__:
    from ._child import child_process
else:
    from _child import child_process

from hayabusa.db import Database, DbError
from hayabusa import Hayabusa, HTTPException, serve, threaded

PORT = 8020


def _pg_up():
    import socket
    try:
        socket.create_connection(("127.0.0.1", 5433), 0.5).close()
        return True
    except OSError:
        return False


PG_UP = _pg_up()  # tests/pg_setup.sh starts the Postgres these cases expect
needs_pg = unittest.skipUnless(PG_UP, "no Postgres on 127.0.0.1:5433 (run tests/pg_setup.sh)")

# ---- the app under test ---------------------------------------------------------
app = Hayabusa()
order = []


@app.use
def timing(c, next):
    order.append("outer-in")
    res = next()
    order.append("outer-out")
    c.header("X-Timing", "1")
    return res


@app.use("/api/*")
def auth(c, next):
    if c.req.header("Authorization") != "Bearer ok":
        raise HTTPException(401, "unauthorized")
    c.set("user", "alice")
    return next()


@app.get("/")
def index(c):
    return c.text("hello")


app.get("/lambda", lambda c: c.json({"ok": True}))


@app.get("/users/:id{[0-9]+}")
def user(c):
    return c.json({"id": int(c.req.param("id")), "q": c.req.query("q"), "tags": c.req.queries("t")})


@app.get("/users/:name")
def user_by_name(c):
    return c.text("name=" + c.req.param("name"))


@app.get("/files/*")
def files(c):
    return c.text("file:" + c.req.path)


@app.get("/api/me")
def me(c):
    return c.json({"user": c.get("user")})


@app.post("/echo")
def echo(c):
    return c.json({"got": c.req.json(), "ct": c.req.header("content-type")})


@app.post("/raw")
def raw(c):
    return c.body(c.req.body)


@app.post("/form")
def form(c):
    return c.json(c.req.parseBody())


@app.get("/boom")
def boom(c):
    raise RuntimeError("kaboom")


@app.get("/inject")
def inject(c):
    c.header("X-Bad", "a\r\nSet-Cookie: pwned=1")
    return c.text("no")


@app.get("/nocontent")
def nocontent(c):
    return c.newResponse(b"", 204)


@app.get("/go")
def go(c):
    return c.redirect("/")


@app.get("/html")
def html(c):
    return c.html("<b>hi</b>", headers={"X-Extra": "y"})


@app.get("/slow")
def slow(c):
    time.sleep(1.5)
    return c.text("slow done")


@app.get("/pid")
def pid(c):
    return c.text(str(os.getpid()))


@app.get("/crash")
def crash(c):
    os._exit(3)


DB = Database("postgresql://bench_scram:s3cret-scram@127.0.0.1:5433/postgres?sslmode=require")


@app.get("/db")
def db(c):
    return c.json(DB.sql("select count(*) from items").scalar())


STREAM_MARK = "/tmp/hayabusa_stream_closed"


@app.get("/stream")
def stream(c):
    def gen():
        try:
            for i in range(3):
                yield "part%d;" % i
                time.sleep(0.05)
        finally:
            Path(STREAM_MARK).write_text("closed")
    return c.stream(gen())


@app.get("/longstream")
def longstream(c):
    def gen():
        try:
            for i in range(100):  # 5 seconds unless the client goes away
                yield "x" * 1000
                time.sleep(0.05)
        finally:
            Path(STREAM_MARK).write_text("closed")
    return c.stream(gen())


@app.get("/sse")
def sse(c):
    def gen():
        for i in range(int(c.req.query("n") or 3)):
            yield "data: %d\n\n" % i
            time.sleep(float(c.req.query("delay") or 0))
    return c.stream(gen(), content_type="text/event-stream")


@app.get("/stuckstream")
def stuckstream(c):
    def gen():
        yield "first;"
        time.sleep(10)  # a generator stuck on something that never answers
        yield "late;"
    return c.stream(gen())


@app.get("/spin")
def spin(c):
    while True:  # an inline handler that never returns
        time.sleep(0.01)


@app.get("/hang")
@threaded
def hang(c):
    time.sleep(5)
    return c.text("late")


@app.get("/tquick")
@threaded
def tquick(c):
    return c.text("quick")


_pushes = []  # per worker: the open push responses


@app.get("/push")
def push_open(c):
    ch = c.push()
    ch.send("data: hello\n\n")  # before the head went out: sent right after it
    _pushes.append(ch)
    ch.on_close = lambda: _pushes.remove(ch)
    return ch


@app.post("/push/send")
@threaded  # from a pool thread, as an app would from a queue consumer
def push_send(c):
    for ch in list(_pushes):
        ch.send(c.req.text())
    return c.text(str(len(_pushes)))


@app.post("/push/end")
def push_end(c):
    for ch in list(_pushes):
        ch.close()
    return c.text("ok")


@app.get("/big")
def big(c):
    return c.body(b"x" * (8 << 20))


@app.get("/badstream")
def badstream(c):
    def gen():
        yield "ok;"
        raise RuntimeError("generator blew up")
    return c.stream(gen())


@app.post("/upload")
def upload(c):
    form = c.req.parseBody()
    return c.json({k: (v.filename, v.content_type, len(v.data)) if hasattr(v, "data") else v for k, v in form.items()})


api = Hayabusa()
api.get("/ping", lambda c: c.text("pong"))


@api.use
def tag(c, next):
    res = next()
    c.header("X-Sub", "1")
    return res


app.route("/v1", api)


@app.notFound
def nf(c):
    return c.json({"error": "nope", "path": c.req.path}, 404)


@app.onError
def err(e, c):
    return c.json({"error": str(e)}, 500)


# ---- helpers ---------------------------------------------------------------------
def raw_request(data, port=PORT, read_timeout=3.0, until_close=False):
    s = socket.create_connection(("127.0.0.1", port))
    s.settimeout(read_timeout)
    s.sendall(data)
    out = b""
    try:
        while True:
            d = s.recv(65536)
            if not d:
                break
            out += d
            if not until_close and out.count(b"\r\n\r\n") and _complete(out):
                break
    except socket.timeout:
        pass
    s.close()
    return out


def _complete(out):
    h, _, b = out.partition(b"\r\n\r\n")
    for line in h.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            return len(b) >= int(line.split(b":")[1])
    return True


def status_of(resp):
    return int(resp.split(b" ", 2)[1]) if resp else None


class InProcess(unittest.TestCase):
    def test_control_characters_in_the_path_are_refused(self):
        a = Hayabusa()
        a.use("/admin", lambda c, next: c.text("sign in", 401))
        a.get("/admin", lambda c: c.text("secret"))
        a.get("/users/:id{[0-9]+}", lambda c: c.text(c.req.param("id")))
        a.get("/:page{[a-z]+}", lambda c: c.text("page"))
        self.assertEqual(a.request("/users/12%0A")[0], 400)  # "$" matched before the newline
        self.assertEqual(a.request("/admin%0A")[0], 400)      # skipped the exact-path middleware
        self.assertEqual(a.request("/admin")[0], 401)
        self.assertEqual(a.request("/users/12")[::2], (200, b"12"))

    def test_content_type_cannot_add_headers(self):
        a = Hayabusa()
        a.get("/f", lambda c: c.body(b"x", content_type=c.req.query("t")))
        a.get("/s", lambda c: c.stream(iter([b"x"]), content_type=c.req.query("t")))
        for path in ("/f", "/s"):
            st, h, _ = a.request(path + "?t=text/plain%0d%0aSet-Cookie:%20pwn=1")
            self.assertEqual((st, "set-cookie" in h), (500, False))
        self.assertEqual(a.request("/f?t=text/csv")[1]["content-type"], "text/csv")

    def test_many_tiny_multipart_parts_are_refused_before_parsing(self):
        body = b"--b\r\n\r\n" * 150_000
        t = time.perf_counter()
        st, _, b = app.request("/form", "POST", {"Content-Type": "multipart/form-data; boundary=b"}, body)
        self.assertEqual((st, b), (413, b"too many multipart parts"))
        self.assertLess(time.perf_counter() - t, 1.0)  # parsing it took about 10 s

    def test_deeply_nested_json_is_a_bad_request(self):
        self._deep_json()

    def test_json_of_database_values(self):
        import datetime, decimal, uuid
        from hayabusa.server import _dumps

        class Row:
            def to_dict(self):
                return {"r": 1}
        u = uuid.UUID(int=1)
        v = [datetime.datetime(2024, 1, 2, 3, 4, 5), datetime.date(2024, 1, 2), datetime.time(3, 4),
             decimal.Decimal("1.10"), u, b"\x00\xff", bytearray(b"a"), Row()]
        want = ('["2024-01-02T03:04:05","2024-01-02","03:04:00","1.10","%s","AP8=","YQ==",{"r":1}]' % u).encode()
        for _ in range(2):  # the second time from the converters learned by type
            self.assertEqual(_dumps(v), want)
        with self.assertRaises(TypeError):
            _dumps([object()])

    def test_push_in_process(self):
        st, h, b = app.request("/push")
        self.assertEqual((st, h["content-type"], h["transfer-encoding"]), (200, "text/event-stream", "chunked"))
        self.assertEqual(b, b"d\r\ndata: hello\n\n\r\n0\r\n\r\n")
        self.assertEqual(_pushes, [])  # on_close ran
        self.assertEqual(app.request("/push", "HEAD")[2], b"")

    def _deep_json(self):
        a = Hayabusa()
        a.post("/j", lambda c: c.json(c.req.json()))
        self.assertEqual(a.request("/j", "POST", body=b"[" * 200_000)[0], 400)

    def test_chunked_body_decoding_resumes(self):
        from hayabusa.server import _dechunk
        raw = b"1\r\nX\r\n" * 100_000 + b"0\r\n\r\n"  # 600 KB of framing for a 100 KB body
        state, buf, t = [], b"", time.perf_counter()
        for i in range(0, len(raw), 4096):  # arriving in pieces, as from a socket
            buf += raw[i:i + 4096]
            r = _dechunk(buf, 0, 1 << 20, state)
        self.assertEqual(r, (b"X" * 100_000, len(raw)))
        self.assertLess(time.perf_counter() - t, 2.0)  # re-parsing from the start each time took minutes
        self.assertEqual(_dechunk(b"3\r\nabc\r\n0\r\n\r\n", 0, 10), (b"abc", 13))
        self.assertEqual(_dechunk(b"0\r\nA: 1\r\nB: 2\r\n\r\n", 0, 10), (b"", 17))
        with self.assertRaises(ValueError):  # trailers are parsed again on every read, so they are capped in total
            _dechunk(b"0\r\n" + b"T: 1\r\n" * 2000, 0, 10, [])

    def test_chunked_upload_holds_only_the_unfinished_chunk(self):
        from hayabusa.server import _Conn
        head = b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
        chunks = [b"%x\r\n%s\r\n" % (n, bytes([97 + n % 26]) * n) for n in (1, 7, 3) + (5000,) * 30 + (5,)]
        raw = head + b"".join(chunks) + b"0\r\nT: 1\r\n\r\nGET / HTTP/1.1\r\nHost: x\r\n\r\n"
        st, out, most = _Conn(), b"", 0
        for i in range(0, len(raw), 1000):  # what the loop does with each read
            data = raw[i:i + 1000]
            if st.need:  # a chunk of known size: pieces are collected, not appended to the buffer
                st.size = st.size or len(st.buf)
                st.parts.append(data)
                st.size += len(data)
                if st.size < st.need:
                    continue
                st.buf, st.parts, st.need, st.size = b"".join([st.buf] + st.parts), [], 0, 0
            else:
                st.buf += data
            most = max(most, len(st.buf))
            out += app._process(st)[0]
        body = b"".join(c.split(b"\r\n")[1] for c in chunks)
        self.assertIn(b"Content-Length: %d" % len(body), out)
        self.assertIn(body, out)
        self.assertTrue(out.endswith(b"hello"), out[-200:])  # the pipelined request after it
        self.assertLess(most, len(head) + 5000 + 2000)  # one chunk at most; it held the whole body: quadratic copying

    def test_middleware_decided_per_route_matches_per_path(self):
        a = Hayabusa()
        pats = [None, "*", "/api/*", "/api", "/ap/*", "/api/users/*", "/api/users/7", "/files/a/*", "/x", "/a:b/*", "/a"]
        for pat in pats:
            mw = (lambda pat: lambda c, next: next())(pat)
            a.use(mw) if pat is None else a.use(pat, mw)
        for p in ("/api/users/:id", "/api/:part", "/:any/users/:id", "/files/*", "/ap:x/*", "/a:b/:c", "/:x", "/a:"):
            a.get(p, lambda c: c.text("x"))
        a._freeze()
        paths = ["/api/users/7", "/api/users/8", "/api/x", "/apix/users/1", "/api/users", "/files/a/b", "/files/b",
                 "/api", "/ap/q", "/apq/w", "/a:b/z", "/afoo/z", "/x", "/a", "/zzz/users/7", "/a:"]
        for path in paths:
            route = a._dispatch(b"GET", path.encode())
            self.assertEqual(route[1], a._mws_for(path), path)

    def test_routes_are_tried_in_order_within_their_first_segment(self):
        a = Hayabusa()
        for i in range(100):
            a.get("/r%d/:id" % i, lambda c, i=i: c.text("r%d" % i))
        a.get("/users/:id{[0-9]+}", lambda c: c.text("user"))
        a.get("/:a/:b", lambda c: c.text("any"))
        a.get("/users/:name", lambda c: c.text("name"))  # added after "/:a/:b", which matches first
        a.get("/files/*", lambda c: c.text("files"))
        a.all("/x:y/:z", lambda c: c.text("colon"))
        self.assertEqual(a.request("/users/1")[2], b"user")
        self.assertEqual(a.request("/users/bob")[2], b"any")
        self.assertEqual(a.request("/files/a/b")[2], b"files")
        self.assertEqual(a.request("/files")[0], 404)
        self.assertEqual(a.request("/r99/5")[2], b"r99")
        self.assertEqual(a.request("/r99")[0], 404)
        self.assertEqual(a.request("/r99x/5")[2], b"any")  # a first segment no route names: the shared routes
        self.assertEqual(a.request("/xay/1", method="POST")[2], b"colon")  # ":y" inside the first segment
        self.assertEqual(a.request("/x:y/1", method="POST")[2], b"colon")
        self.assertEqual(a.request("/caf%C3%A9/1")[2], b"any")

    def test_routes_and_types(self):
        self.assertEqual(app.request("/")[::2], (200, b"hello"))
        st, h, b = app.request("/lambda")
        self.assertEqual((st, h["content-type"], b), (200, "application/json", b'{"ok":true}'))

    def test_params_query_regex(self):
        st, _, b = app.request("/users/42?q=a+b&t=x&t=y")
        self.assertEqual(b, b'{"id":42,"q":"a b","tags":["x","y"]}')
        self.assertEqual(app.request("/users/bob")[2], b"name=bob")  # regex constraint falls through
        self.assertEqual(app.request("/files/a/b.txt")[2], b"file:/files/a/b.txt")
        self.assertEqual(app.request("/users/caf%C3%A9")[2], "name=café".encode())
        sub = Hayabusa()
        sub.get("/r/:room{[a-z0-9]{1,5}}", lambda c: c.text(c.req.param("room")))  # quantifier braces in constraint
        self.assertEqual(sub.request("/r/ab12")[::2], (200, b"ab12"))
        self.assertEqual(sub.request("/r/abcdef")[0], 404)

    def test_middleware_order_and_after_next_header(self):
        order.clear()
        st, h, _ = app.request("/")
        self.assertEqual(order, ["outer-in", "outer-out"])
        self.assertEqual(h["x-timing"], "1")

    def test_scoped_middleware_and_vars(self):
        self.assertEqual(app.request("/api/me")[0], 401)
        self.assertEqual(app.request("/api/me", headers={"Authorization": "Bearer ok"})[2], b'{"user":"alice"}')
        self.assertEqual(app.request("/")[0], 200)  # /api/* middleware must not touch other paths

    def test_sub_app(self):
        st, h, b = app.request("/v1/ping")
        self.assertEqual((st, b, h.get("x-sub")), (200, b"pong", "1"))
        self.assertNotIn("x-sub", app.request("/")[1])

    def test_not_found_and_errors(self):
        st, h, b = app.request("/missing")
        self.assertEqual((st, b), (404, b'{"error":"nope","path":"/missing"}'))
        self.assertEqual(app.request("/missing")[1]["x-timing"], "1")  # middleware runs for 404 too
        self.assertEqual(app.request("/boom")[::2], (500, b'{"error":"kaboom"}'))
        self.assertEqual(app.request("/", method="POST")[0], 404)

    def test_body_handling(self):
        st, _, b = app.request("/echo", "POST", {"Content-Type": "application/json"}, '{"a":[1,2]}')
        self.assertEqual(b, b'{"got":{"a":[1,2]},"ct":"application/json"}')
        self.assertEqual(app.request("/echo", "POST", {}, "{bad")[0], 400)
        self.assertEqual(app.request("/form", "POST", {"Content-Type": "application/x-www-form-urlencoded"},
                                     "a=1&b=x+y%21")[2], b'{"a":"1","b":"x y!"}')
        self.assertEqual(app.request("/form", "POST", {}, "a=1")[0], 415)

    def test_stream_in_process(self):
        st, h, b = app.request("/stream")
        self.assertEqual((st, h["transfer-encoding"]), (200, "chunked"))
        self.assertEqual(b, b"6\r\npart0;\r\n6\r\npart1;\r\n6\r\npart2;\r\n0\r\n\r\n")
        self.assertEqual(app.request("/stream", method="HEAD")[2], b"")

    def test_multipart(self):
        bnd = "XyZ"
        body = ("--XyZ\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\nhello wörld\r\n"
                "--XyZ\r\nContent-Disposition: form-data; name=\"file\"; filename=\"../../etc/passwd\"\r\n"
                "Content-Type: text/plain\r\n\r\nroot:x:0:0\r\n--XyZ--\r\n").encode()
        st, _, b = app.request("/upload", "POST", {"Content-Type": "multipart/form-data; boundary=" + bnd}, body)
        self.assertEqual((st, b), (200, '{"title":"hello wörld","file":["passwd","text/plain",10]}'.encode()))
        self.assertEqual(app.request("/upload", "POST", {"Content-Type": "multipart/form-data"}, body)[0], 400)
        self.assertEqual(app.request("/upload", "POST", {"Content-Type": "multipart/form-data; boundary=nope"},
                                     b"garbage")[0], 400)
        odd = (b"--XyZ\r\nContent-Disposition: form-data; name=\"title\"\r\nContent-Type: text/plain; charset=bogus"
               b"\r\n\r\nhi\r\n--XyZ\r\nContent-Disposition: form-data; name=\"file\"; filename=\"f\"\r\n\r\n\r\n--XyZ--\r\n")
        st, _, b = app.request("/upload", "POST", {"Content-Type": "multipart/form-data; boundary=XyZ"}, odd)
        self.assertEqual(st, 200)  # an unknown charset was a 500
        for name in ("a/..", "..", "a/."):  # os.path.join(dir, filename) would name dir's parent or dir itself
            dots = ('--XyZ\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n\r\nx\r\n--XyZ--\r\n'
                    % name).encode()
            st, _, b = app.request("/upload", "POST", {"Content-Type": "multipart/form-data; boundary=XyZ"}, dots)
            self.assertEqual((st, b), (200, b'{"file":["","text/plain",1]}'), name)
        nl = b"\n" * (8 << 20)
        big = b'--XyZ\r\nContent-Disposition: form-data; name="f"; filename="a"\r\n\r\n' + nl + b"\r\n--XyZ--\r\n"
        t = time.perf_counter()
        st, _, b = app.request("/upload", "POST", {"Content-Type": "multipart/form-data; boundary=XyZ"}, big)
        self.assertEqual((st, b), (200, b'{"f":["a","text/plain",%d]}' % len(nl)))
        self.assertLess(time.perf_counter() - t, 1.0)  # the email parser took 3 s on this
        for bad in (b"--XyZ\r\n\r\nno closing delimiter", b"junk--XyZ\r\n\r\nx\r\n--XyZ--", b"--XyZjunk\r\n\r\nx\r\n--XyZ--"):
            self.assertEqual(app.request("/upload", "POST", {"Content-Type": "multipart/form-data; boundary=XyZ"},
                                         bad)[0], 400, bad)

    def test_header_injection_blocked(self):
        st, h, _ = app.request("/inject")
        self.assertEqual(st, 500)
        self.assertNotIn("set-cookie", h)

    def test_special_responses(self):
        st, h, b = app.request("/nocontent")
        self.assertEqual((st, b), (204, b""))
        self.assertNotIn("content-length", h)
        st, h, _ = app.request("/go")
        self.assertEqual((st, h["location"]), (302, "/"))
        st, h, b = app.request("/html")
        self.assertEqual((h["content-type"], h["x-extra"], b), ("text/html; charset=UTF-8", "y", b"<b>hi</b>"))
        st, h, b = app.request("/", method="HEAD")
        self.assertEqual((st, h["content-length"], b), (200, "5", b""))


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pid = os.fork()
        if cls.pid == 0:
            with child_process():
                os.setsid()
                import logging
                logging.getLogger("hayabusa").setLevel(logging.CRITICAL)
                serve(app, port=PORT, workers=2, request_timeout=1, idle_timeout=1, grace=5, max_buffered=4 * 1024 * 1024)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", PORT)).close()
                return
            except OSError:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        try:
            os.kill(cls.pid, signal.SIGTERM)
            os.waitpid(cls.pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass

    def test_keepalive_and_pipelining(self):
        r = raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n" * 3 + b"GET /lambda HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
                        until_close=True)
        self.assertEqual(r.count(b"HTTP/1.1 200"), 4)
        self.assertTrue(r.endswith(b'{"ok":true}'))
        self.assertIn(b"Connection: close", r)

    def test_http10_closes(self):
        r = raw_request(b"GET / HTTP/1.0\r\n\r\n", until_close=True)
        self.assertTrue(r.startswith(b"HTTP/1.1 200") and r.endswith(b"hello"))

    def test_chunked(self):
        body = b"4\r\n{\"a\"\r\n3;ext=1\r\n:1}\r\n0\r\nX-Trailer: t\r\n\r\n"
        r = raw_request(b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n" + body)
        self.assertTrue(r.endswith(b'{"a":1}'), r)
        big = b"".join(b"3000\r\n" + bytes([97 + i % 26]) * 0x3000 + b"\r\n" for i in range(160))  # 2 MB, across reads
        r = raw_request(b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n" + big + b"0\r\n\r\n")
        self.assertTrue(r.endswith(b"".join(bytes([97 + i % 26]) * 0x3000 for i in range(160))), r[:200])
        for bad in (b"zz\r\nab\r\n0\r\n\r\n", b"2\r\nabc\r\n0\r\n\r\n", b"+2\r\nab\r\n0\r\n\r\n"):
            r = raw_request(b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n" + bad)
            self.assertEqual(status_of(r), 400, bad)

    def test_smuggling_and_malformed(self):
        cases = {
            b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n": 400,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 3\r\nContent-Length: 4\r\n\r\nabcd": 400,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: -1\r\n\r\n": 400,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 0x10\r\n\r\n": 400,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: gzip\r\n\r\n": 501,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n\r\n": 400,
            b"GET / HTTP/1.1\r\nHost: x\r\nX-A: 1\r\n folded\r\n\r\n": 400,
            b"GET / HTTP/1.1\r\nHost: x\nX-A: 1\r\n\r\n": 400,
            b"GET / HTTP/2.0\r\n\r\n": 505,
            b"get / HTTP/1.1\r\n\r\n": 400,
            b"GET http://evil/ HTTP/1.1\r\n\r\n": 400,
            b"GET /a\x01b HTTP/1.1\r\n\r\n": 400,
            b"GET /caf\xc3\xa9 HTTP/1.1\r\nHost: x\r\n\r\n": 400,
            b"GET / HTTP/1.1\r\n\r\n": 400,
            b"GET / HTTP/1.1\r\nHost: a\r\nHost: b\r\n\r\n": 400,
            b"GET / HTTP/1.1\r\nHost: x\r\nContent-Length : 5\r\n\r\nhello": 400,
            b"GET / HTTP/1.1\r\nHost: x\r\nX-A: a\x00b\r\n\r\n": 400,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\nContent-Length: 5\r\n\r\n": 400,
            b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n1\r\na\r\n0\r\nT: 1\n\r\n": 400,
            b"GET  / HTTP/1.1\r\n\r\n": 400,
        }
        for req, want in cases.items():
            self.assertEqual(status_of(raw_request(req)), want, req)

    def test_limits(self):
        big_head = b"GET / HTTP/1.1\r\nHost: x\r\nX-Big: " + b"a" * 20000 + b"\r\n\r\n"
        self.assertEqual(status_of(raw_request(big_head)), 431)
        many = b"GET / HTTP/1.1\r\n" + b"".join(b"X-%d: 1\r\n" % i for i in range(150)) + b"\r\n"
        self.assertEqual(status_of(raw_request(many)), 431)
        self.assertEqual(status_of(raw_request(b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 99999999999\r\n\r\n")), 413)

    def test_expect_continue(self):
        s = socket.create_connection(("127.0.0.1", PORT))
        s.settimeout(2)
        s.sendall(b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nExpect: 100-continue\r\n\r\n")
        self.assertEqual(s.recv(100), b"HTTP/1.1 100 Continue\r\n\r\n")
        s.sendall(b"hello")
        r = s.recv(1000)
        s.close()
        self.assertTrue(r.startswith(b"HTTP/1.1 200") and r.endswith(b"hello"))

    def test_request_timeout_slowloris(self):
        s = socket.create_connection(("127.0.0.1", PORT))
        s.settimeout(5)
        s.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n")
        t = time.time()
        for _ in range(4):  # keep dripping bytes: activity must not extend the request deadline
            time.sleep(0.5)
            try:
                s.sendall(b"X-Drip: 1\r\n")
            except OSError:
                break
        r = s.recv(1000)
        s.close()
        self.assertEqual(status_of(r), 408)
        self.assertLess(time.time() - t, 3.5)

    def test_idle_timeout(self):
        s = socket.create_connection(("127.0.0.1", PORT))
        s.settimeout(5)
        t = time.time()
        self.assertEqual(s.recv(10), b"")  # server closes the idle connection
        self.assertLess(time.time() - t, 3.5)
        s.close()

    def test_streaming_live(self):
        r = raw_request(b"GET /stream HTTP/1.1\r\nHost: x\r\n\r\nGET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
                        until_close=True)
        self.assertIn(b"6\r\npart2;\r\n0\r\n\r\nHTTP/1.1 200 OK", r)  # pipelined request served after the stream
        self.assertTrue(r.endswith(b"hello"))
        r = raw_request(b"GET /stream HTTP/1.0\r\n\r\n", until_close=True)
        self.assertTrue(r.endswith(b"\r\n\r\npart0;part1;part2;"), r)  # HTTP/1.0: raw body, end = close
        t0 = time.time()
        r = raw_request(b"GET /sse?n=4&delay=0.3 HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n", read_timeout=5,
                        until_close=True)
        self.assertEqual(r.count(b"data: "), 4)
        self.assertGreater(time.time() - t0, 0.9)
        self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")), 200)

    def test_slow_streams_do_not_block_other_requests(self):
        import threading
        results = []

        def sse_client():
            r = raw_request(b"GET /sse?n=8&delay=0.25 HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n",
                            read_timeout=10, until_close=True)
            results.append(r.count(b"data: "))
        ts = [threading.Thread(target=sse_client) for _ in range(30)]  # 30 streams x 2 s each on 2 workers
        for th in ts:
            th.start()
        time.sleep(0.3)
        worst = 0.0
        for _ in range(20):
            t0 = time.time()
            self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")), 200)
            worst = max(worst, time.time() - t0)
            time.sleep(0.05)
        for th in ts:
            th.join()
        self.assertEqual(results, [8] * 30)
        self.assertLess(worst, 0.2)  # a blocking design would wait ~2 s behind the streams

    def test_failing_generator_closes_only_its_connection(self):
        r = raw_request(b"GET /badstream HTTP/1.1\r\nHost: x\r\n\r\n", until_close=True)
        self.assertIn(b"3\r\nok;\r\n", r)
        self.assertFalse(r.endswith(b"0\r\n\r\n"))  # no clean terminator: client can tell it was cut
        self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")), 200)

    def test_stream_client_disconnect_runs_finally(self):
        try:
            os.remove(STREAM_MARK)
        except FileNotFoundError:
            pass
        s = socket.create_connection(("127.0.0.1", PORT))
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")  # RST on close
        s.sendall(b"GET /longstream HTTP/1.1\r\nHost: x\r\n\r\n")
        got = b""
        while b"xxxx" not in got:  # generator must have started: an unstarted one has no finally to run
            got += s.recv(4096)
        s.close()
        time.sleep(1)
        self.assertTrue(os.path.exists(STREAM_MARK))  # generator closed long before its 5 s natural end

    def test_stuck_stream_releases_a_departed_client(self):
        s = socket.create_connection(("127.0.0.1", PORT))
        s.settimeout(5)
        s.sendall(b"GET /stuckstream HTTP/1.1\r\nHost: x\r\n\r\n")
        r = b""
        while b"first;" not in r:
            r += s.recv(1000)
        s.shutdown(socket.SHUT_WR)  # the client is done: the server must close although the generator is stuck
        t = time.time()
        while s.recv(1000):
            pass
        s.close()
        self.assertLess(time.time() - t, 3.5)

    def test_large_body_in_small_pieces(self):
        import hashlib
        body = bytes(range(256)) * (3 * 4096)  # 3 MiB
        s = socket.create_connection(("127.0.0.1", PORT))
        s.settimeout(10)
        s.sendall(b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(body))
        for i in range(0, len(body), 4096):
            s.sendall(body[i:i + 4096])
        r = b""
        while len(r) < len(body) or b"\r\n\r\n" not in r:
            d = s.recv(1 << 20)
            if not d:
                break
            r += d
        s.close()
        head, _, got = r.partition(b"\r\n\r\n")
        self.assertEqual(status_of(head), 200)
        self.assertEqual(hashlib.sha256(got).hexdigest(), hashlib.sha256(body).hexdigest())

    def test_buffer_budget_sheds_load(self):
        socks, statuses = [], []
        for _ in range(6):  # 6 x 2 MiB partial bodies against a 4 MiB per-worker budget
            s = socket.create_connection(("127.0.0.1", PORT))
            s.settimeout(3)
            s.sendall(b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 3000000\r\n\r\n" + b"a" * 2000000)
            socks.append(s)
        time.sleep(0.5)
        for s in socks:
            try:
                statuses.append(status_of(s.recv(200)))
            except (socket.timeout, OSError):
                statuses.append(None)
            s.close()
        self.assertIn(503, statuses)
        self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")), 200)

    def test_worker_restart(self):
        raw_request(b"GET /crash HTTP/1.1\r\nHost: x\r\n\r\n", read_timeout=1)
        time.sleep(1.5)
        for _ in range(4):  # both workers answer again
            self.assertEqual(status_of(raw_request(b"GET /pid HTTP/1.1\r\nHost: x\r\n\r\n")), 200)

    @needs_pg
    def test_db_scram_tls_and_reconnect(self):
        r = raw_request(b"GET /db HTTP/1.1\r\nHost: x\r\n\r\n")
        self.assertEqual(status_of(r), 200, r)
        admin = Database("postgresql://postgres@127.0.0.1:5433/postgres")
        admin.sql("select pg_terminate_backend(pid) from pg_stat_activity where usename = 'bench_scram'").run()
        admin.close()
        r = raw_request(b"GET /db HTTP/1.1\r\nHost: x\r\n\r\n")  # may fail once per worker: never retried
        oks = sum(status_of(raw_request(b"GET /db HTTP/1.1\r\nHost: x\r\n\r\n")) == 200 for _ in range(6))
        self.assertGreaterEqual(oks, 4)  # every worker reconnects on its next request


class ChildProcessTests(unittest.TestCase):
    def test_failed_start_exits_child(self):
        import contextlib
        import io
        pid = os.fork()
        if pid == 0:
            with contextlib.redirect_stderr(io.StringIO()), child_process():
                raise OSError("startup failed")
            os._exit(2)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 1)


class DatabaseTests(unittest.TestCase):
    @needs_pg
    def test_query_timeout_cancels_the_statement(self):
        db = Database("postgresql://postgres@127.0.0.1:5433/postgres?query_timeout=0.5")
        t0 = time.time()
        with self.assertRaises(DbError):
            db.sql("select pg_sleep(3)").run()
        self.assertLess(time.time() - t0, 1.5)
        self.assertEqual(db.sql("select 1").scalar(), 1)  # the connection survives the cancel
        db.close()

    def test_default_workers_respects_cpu_quota(self):
        from hayabusa import server
        orig = server._cgroup_cpu_limit
        try:
            server._cgroup_cpu_limit = lambda: 0.5
            cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()  # as default_workers() counts
            self.assertEqual(server.default_workers(), min(2, cpus))
            server._cgroup_cpu_limit = lambda: 64.0
            self.assertEqual(server.default_workers(), cpus)  # quota above cores: cores win
        finally:
            server._cgroup_cpu_limit = orig


def _start(port, target=None, **opts):
    """fork a server in its own process group -> master pid; target() replaces serve(app, ...)"""
    pid = os.fork()
    if pid == 0:
        with child_process():
            os.setsid()
            import logging
            logging.getLogger("hayabusa").setLevel(logging.CRITICAL)
            (target or (lambda: serve(app, port=port, **opts)))()
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port)).close()
            break
        except OSError:
            time.sleep(0.1)
    return pid


def _wait(pid, seconds):
    """-> exit code, or None if the process is still running after `seconds`"""
    end = time.time() + seconds
    while time.time() < end:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.05)
    return None


def _kill(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
    except (ProcessLookupError, ChildProcessError):
        pass


class Recovery(unittest.TestCase):
    def test_threaded_admission_and_recovery(self):
        import json
        import threading
        port = PORT + 14

        def target():
            a = Hayabusa()
            ready = threading.Event()
            a.get("/stats", lambda c: c.json(a.worker_stats()))

            @a.get("/release")
            def release(c):
                ready.set()
                return c.text("released")

            @a.post("/work")
            @threaded
            def work(c):
                ready.wait(15)
                return c.text(str(len(c.req.body)))

            serve(a, host="127.0.0.1", port=port, workers=1, threads=1, max_queue=1,
                  max_buffered=8192, metrics_interval=1, idle_timeout=0.2)

        def post(n):
            return b"POST /work HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % n + b"a" * n

        def wait_for(count, after=-1):
            end = time.monotonic() + 5
            while True:
                reply = raw_request(b"GET /stats HTTP/1.1\r\nHost: x\r\n\r\n", port)
                stats = json.loads(reply.split(b"\r\n\r\n")[1])
                if stats.get("threaded_outstanding") == count and stats["handlers_total"] > after:
                    return stats
                self.assertLess(time.monotonic(), end, stats)
                time.sleep(0.05)

        pid = _start(port, target)
        try:
            import contextlib
            with contextlib.ExitStack() as sockets:
                first = sockets.enter_context(socket.create_connection(("127.0.0.1", port), 5))
                first.sendall(post(6000))
                self.assertEqual(wait_for(1)["threaded_body_bytes"], 6000)
                self.assertEqual(status_of(raw_request(post(3000), port)), 503)  # body budget
                second = sockets.enter_context(socket.create_connection(("127.0.0.1", port), 5))
                second.sendall(post(1000))
                stats = wait_for(2)
                self.assertEqual(stats["threaded_body_bytes"], 7000)
                self.assertGreater(stats["handlers_total"], 0)
                self.assertEqual(status_of(raw_request(post(0), port)), 503)  # queue limit
                first.close()  # the busy thread still holds its body after the socket is gone
                stats = wait_for(2, stats["handlers_total"])
                self.assertEqual(stats["threaded_body_bytes"], 7000)
                raw_request(b"GET /release HTTP/1.1\r\nHost: x\r\n\r\n", port)
                self.assertEqual(status_of(second.recv(1024)), 200)
                stats = wait_for(0)
                self.assertEqual(stats["overload_503_total"], 2)
                self.assertEqual(stats["threaded_body_bytes"], 0)
                self.assertEqual(status_of(raw_request(post(8192), port)), 200)
        finally:
            _kill(pid)

    def test_full_pool_answers_503(self):
        port = PORT + 5
        pid = _start(port, workers=1, threads=2, request_timeout=1)
        socks = []
        try:
            for _ in range(2):  # both pool threads stuck for 5 s
                socks.append(socket.create_connection(("127.0.0.1", port)))
                socks[-1].sendall(b"GET /hang HTTP/1.1\r\nHost: x\r\n\r\n")
            time.sleep(0.2)
            t = time.time()
            r = raw_request(b"GET /tquick HTTP/1.1\r\nHost: x\r\n\r\n", port, read_timeout=6)
            self.assertEqual(status_of(r), 503)
            self.assertLess(time.time() - t, 3)
            self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", port)), 200)
            keep = socket.create_connection(("127.0.0.1", port))
            socks.append(keep)
            for x in socks[:2]:  # the stuck handlers finish; then a pool thread reaches the request shed with 503
                x.settimeout(7)
                self.assertIn(b"late", x.recv(65536))
            time.sleep(0.5)
            keep.settimeout(3)  # a worker that crashed on the shed request would have closed this connection
            keep.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertEqual(status_of(keep.recv(65536)), 200)
        finally:
            for x in socks:
                x.close()
            _kill(pid)

    def test_results_added_at_the_same_moment_wake_the_loop(self):
        port = PORT + 13

        def target():
            import collections
            import threading

            class SlowAppend(collections.deque):
                def append(self, x):  # the pool threads pause between adding a result and deciding to wake the loop
                    super().append(x)
                    if threading.current_thread().name.startswith("hayabusa-"):
                        time.sleep(0.05)
            collections.deque = SlowAppend
            serve(app, port=port, workers=1)
        pid = _start(port, target)
        socks = [socket.create_connection(("127.0.0.1", port)) for _ in range(8)]
        try:
            for _ in range(3):
                for x in socks:
                    x.settimeout(5)
                    x.sendall(b"GET /tquick HTTP/1.1\r\nHost: x\r\n\r\n")
                for x in socks:  # timed out: every result waited in the queue and the loop slept on
                    self.assertEqual(status_of(x.recv(65536)), 200)
        finally:
            for x in socks:
                x.close()
            _kill(pid)

    def test_a_thread_that_cannot_start_caps_the_pool(self):
        port = PORT + 11

        def target():
            import threading
            start = threading.Thread.start

            def limited(t):  # as on a small box: the third pool thread finds no memory
                if t.name.startswith("hayabusa-") and t.name != "hayabusa-orphan-guard" and int(t.name[9:]) >= 2:
                    raise RuntimeError("can't start new thread")
                start(t)
            threading.Thread.start = limited
            serve(app, port=port, workers=1)
        pid = _start(port, target)
        socks = []
        try:
            for _ in range(4):  # 2 run, 2 wait for a thread
                socks.append(socket.create_connection(("127.0.0.1", port)))
                socks[-1].sendall(b"GET /tquick HTTP/1.1\r\nHost: x\r\n\r\n")
            for x in socks:
                x.settimeout(3)
                self.assertEqual(status_of(x.recv(65536)), 200)
            keep = socks[0]  # same worker, same connection: it did not crash
            keep.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertEqual(status_of(keep.recv(65536)), 200)
        finally:
            for x in socks:
                x.close()
            _kill(pid)

    def test_workers_that_cannot_start_stop_the_server(self):
        port = PORT + 6

        def target():
            bad = Hayabusa()
            bad.get("/", lambda c: c.text("x"))

            def broken():
                raise RuntimeError("cannot start")
            bad._freeze = broken
            try:
                serve(bad, port=port, workers=2)
            except RuntimeError:
                os._exit(7)
        pid = _start(port, target)
        try:
            self.assertEqual(_wait(pid, 15), 7)
        finally:
            _kill(pid)

    def test_stuck_handler_cannot_block_shutdown(self):
        port = PORT + 7
        pid = _start(port, workers=1, worker_timeout=0, grace=1)
        try:
            s = socket.create_connection(("127.0.0.1", port))
            s.sendall(b"GET /spin HTTP/1.1\r\nHost: x\r\n\r\n")
            time.sleep(0.3)
            os.kill(pid, signal.SIGTERM)
            self.assertIsNotNone(_wait(pid, 6), "a stuck handler kept the server from stopping")
            s.close()
        finally:
            _kill(pid)

    def test_unsent_responses_are_capped(self):
        self._unsent_responses_are_capped()

    def test_chunked_and_small_uploads_count_against_the_memory_budget(self):
        self._upload_budget()

    def test_push_responses_hold_no_thread(self):
        port = PORT + 10
        pid = _start(port, workers=1, threads=1, idle_timeout=1)
        socks = []
        try:
            time.sleep(0.8)
            for _ in range(5):  # more open pushes than the worker has threads
                x = socket.create_connection(("127.0.0.1", port))
                x.settimeout(3)
                x.sendall(b"GET /push HTTP/1.1\r\nHost: x\r\n\r\n")
                head = b""
                while b"hello" not in head:
                    head += x.recv(4096)
                self.assertIn(b"Transfer-Encoding: chunked", head)
                socks.append(x)
            time.sleep(1.5)  # past idle_timeout: a push is not idle
            t = time.perf_counter()
            r = raw_request(b"POST /push/send HTTP/1.1\r\nHost: x\r\nContent-Length: 10\r\n\r\ndata: hi\n\n", port)
            self.assertEqual((status_of(r), r.endswith(b"\r\n\r\n5")), (200, True))
            self.assertLess(time.perf_counter() - t, 1)
            for x in socks:
                got = b""
                while b"data: hi" not in got:
                    got += x.recv(4096)
                self.assertIn(b"a\r\ndata: hi\n\n\r\n", got)
            socks.pop().close()  # a client leaves: its on_close runs
            time.sleep(0.3)
            r = raw_request(b"POST /push/send HTTP/1.1\r\nHost: x\r\nContent-Length: 1\r\n\r\nx", port)
            self.assertTrue(r.endswith(b"\r\n\r\n4"), r)
            raw_request(b"POST /push/end HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n", port)
            for x in socks:  # the end of the chunked body, then the close
                got = b""
                while True:
                    d = x.recv(4096)
                    if not d:
                        break
                    got += d
                self.assertTrue(got.endswith(b"0\r\n\r\n"), got)
        finally:
            for x in socks:
                x.close()
            _kill(pid)

    def _upload_budget(self):
        port = PORT + 9
        pid = _start(port, workers=1, max_buffered=4 * 1024 * 1024)
        socks, refused = [], 0
        try:
            time.sleep(0.8)
            for i in range(12):  # 12 x 1 MB, unfinished: 3 times the budget
                x = socket.create_connection(("127.0.0.1", port))
                head = (b"POST /raw HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n200000\r\n" if i % 2 else
                        b"POST /raw HTTP/1.1\r\nHost: x\r\nContent-Length: 1000000\r\n\r\n")
                try:
                    x.sendall(head + b"a" * 900_000)
                except OSError:
                    refused += 1
                socks.append(x)
                time.sleep(0.05)
            for x in socks:
                x.settimeout(0.5)
                try:
                    if x.recv(100).startswith(b"HTTP/1.1 503"):
                        refused += 1
                except (socket.timeout, OSError):
                    pass
            self.assertGreaterEqual(refused, 6)
            self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", port)), 200)
        finally:
            for x in socks:
                x.close()
            _kill(pid)

    def _unsent_responses_are_capped(self):
        port = PORT + 8
        pid = _start(port, workers=1, max_buffered=4 * 1024 * 1024, write_timeout=60)
        socks = []
        try:
            for _ in range(3):  # 3 x 8 MB responses to clients that never read
                x = socket.socket()
                x.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                x.connect(("127.0.0.1", port))
                x.sendall(b"GET /big HTTP/1.1\r\nHost: x\r\n\r\n")
                socks.append(x)
            time.sleep(3)
            dropped = 0
            for x in socks:
                x.settimeout(1)
                try:
                    while x.recv(1 << 20):
                        pass
                    dropped += 1
                except ConnectionResetError:
                    dropped += 1
                except socket.timeout:
                    pass
            self.assertGreaterEqual(dropped, 2)
            self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", port)), 200)
        finally:
            for x in socks:
                x.close()
            _kill(pid)

    def test_dropped_while_a_pipelined_request_waits_behind_a_big_response(self):
        """the second request is parked in st.stream (a @threaded _Job, or a Push before its head is out)
        when write_timeout drops the connection: the worker crashed on the _Job, and on_close never ran"""
        port = PORT + 12
        pid = _start(port, workers=1, write_timeout=1)
        try:
            before = raw_request(b"GET /pid HTTP/1.1\r\nHost: x\r\n\r\n", port).rsplit(b"\r\n\r\n", 1)[1]
            for second in (b"/tquick", b"/push"):
                x = socket.socket()
                x.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                x.connect(("127.0.0.1", port))
                x.sendall(b"GET /big HTTP/1.1\r\nHost: x\r\n\r\nGET " + second + b" HTTP/1.1\r\nHost: x\r\n\r\n")
                time.sleep(2.5)  # never read: write_timeout drops it
                x.close()
            after = raw_request(b"GET /pid HTTP/1.1\r\nHost: x\r\n\r\n", port).rsplit(b"\r\n\r\n", 1)[1]
            self.assertEqual(after, before)  # the same worker: it did not crash
            open_ = raw_request(b"POST /push/send HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n", port)
            self.assertTrue(open_.endswith(b"\r\n\r\n0"), open_)  # on_close forgot the channel
        finally:
            _kill(pid)

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "reads the worker's CPU time from /proc")
    def test_out_of_file_descriptors_does_not_spin(self):
        port = PORT + 4
        pid = os.fork()
        if pid == 0:
            with child_process():
                os.setsid()
                import logging
                import resource
                logging.getLogger("hayabusa").setLevel(logging.CRITICAL)
                resource.setrlimit(resource.RLIMIT_NOFILE, (40, 40))
                serve(app, port=port, workers=1, idle_timeout=30)
        socks = []
        try:
            time.sleep(0.8)
            worker = int(raw_request(b"GET /pid HTTP/1.1\r\nHost: x\r\n\r\n", port).split(b"\r\n\r\n")[1])
            for _ in range(60):  # more connections than the worker has descriptors
                socks.append(socket.create_connection(("127.0.0.1", port)))
            time.sleep(0.5)

            def cpu():
                f = Path("/proc/%d/stat" % worker).read_text().rsplit(")", 1)[1].split()
                return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
            c0 = cpu()
            time.sleep(1.5)
            self.assertLess(cpu() - c0, 0.5, "worker spins while it cannot accept")
            for x in socks:
                x.close()
            socks = []
            time.sleep(1.5)
            self.assertEqual(status_of(raw_request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", port)), 200)
        finally:
            for x in socks:
                x.close()
            os.killpg(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


class GracefulShutdown(unittest.TestCase):
    def test_inflight_stream_finishes(self):
        port = PORT + 2
        pid = os.fork()
        if pid == 0:
            with child_process():
                os.setsid()
                import logging
                logging.getLogger("hayabusa").setLevel(logging.CRITICAL)
                serve(app, port=port, workers=1, grace=5)
        time.sleep(0.8)
        s = socket.create_connection(("127.0.0.1", port))
        s.settimeout(5)
        s.sendall(b"GET /sse?n=6&delay=0.2 HTTP/1.1\r\nHost: x\r\n\r\n")
        time.sleep(0.3)
        os.kill(pid, signal.SIGTERM)
        r = b""
        while True:
            d = s.recv(1000)
            if not d:
                break
            r += d
        s.close()
        os.waitpid(pid, 0)
        self.assertEqual(r.count(b"data: "), 6)
        self.assertTrue(r.endswith(b"0\r\n\r\n"))

    def test_inflight_request_finishes(self):
        port = PORT + 1
        pid = os.fork()
        if pid == 0:
            with child_process():
                os.setsid()
                serve(app, port=port, workers=1, grace=5)
        time.sleep(0.8)
        s = socket.create_connection(("127.0.0.1", port))
        s.settimeout(5)
        s.sendall(b"GET /slow HTTP/1.1\r\nHost: x\r\n\r\n")
        time.sleep(0.3)
        os.kill(pid, signal.SIGTERM)
        r = b""
        while True:
            d = s.recv(1000)
            if not d:
                break
            r += d
        s.close()
        self.assertTrue(r.endswith(b"slow done"), r)
        self.assertIn(b"Connection: close", r)
        os.waitpid(pid, 0)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)

    def test_stop_while_a_crashed_worker_is_restarted(self):
        port = PORT + 3
        for delay in (0.3, 1.0):  # during the master's pause before the restart, and as it forks the new worker
            pid = os.fork()
            if pid == 0:
                with child_process():
                    os.setsid()
                    import logging
                    logging.getLogger("hayabusa").setLevel(logging.CRITICAL)
                    serve(app, port=port, workers=1, grace=2)
            time.sleep(0.5)
            try:
                with socket.create_connection(("127.0.0.1", port)) as client:
                    client.sendall(b"GET /crash HTTP/1.1\r\nHost: x\r\n\r\n")
                time.sleep(delay)
                os.kill(pid, signal.SIGTERM)
                end = time.time() + 6
                while time.time() < end and not os.waitpid(pid, os.WNOHANG)[0]:
                    time.sleep(0.05)
                self.assertLess(time.time(), end, "server did not stop (signal sent %.1f s after the crash)" % delay)
            finally:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=1)
