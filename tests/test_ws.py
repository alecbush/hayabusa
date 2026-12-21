"""WebSocket tests for hayabusa.   python3 test_ws.py"""
import base64
import hashlib
import json
import os
import signal
import socket
import struct
import subprocess
import threading
import time
import unittest
from pathlib import Path

if __package__:
    from ._child import child_process
else:
    from _child import child_process

from hayabusa import Hayabusa, HTTPException, serve, upgradeWebSocket

PORT = 8060

# ---------------------------------------------------------------- app under test
app = Hayabusa()
closed_log = "/tmp/hayabusa_ws_closed"


@app.use("/private/*")
def auth(c, next):
    if c.req.query("token") != "ok":
        raise HTTPException(401, "unauthorized")
    return next()


def echo_events(c):
    def on_open(evt, ws):
        ws.send("pid:%d" % os.getpid())

    def on_message(evt, ws):
        if evt.data == "boom":
            raise RuntimeError("handler failure")
        if evt.data == "push":  # reply later from another thread
            def later():
                for i in range(3):
                    time.sleep(0.05)
                    ws.send("pushed %d" % i)
            threading.Thread(target=later, daemon=True).start()
            return
        if evt.data == "bigpub":  # a thread publishes more than the relay carries: its error, not the worker's crash
            def big():
                try:
                    app.publish("nobody", "x" * (600 * 1024))
                    ws.send("published")
                except ValueError:
                    ws.send("refused")
                ws.subscribe("thr")  # subscriptions changed from a thread take effect in call order
                app.publish("thr", "via thread")
                ws.unsubscribe("thr")
                app.publish("thr", "not delivered")
                ws.send("end")
            threading.Thread(target=big, daemon=True).start()
            return
        if evt.data == "bye":
            ws.close(4000, "server says bye")
            return
        if evt.data == "order":  # sends, a publish and a close in one loop turn must leave in this order
            ws.subscribe("order-%d" % id(ws))
            ws.send("1")
            app.publish("order-%d" % id(ws), "2")
            ws.send("3")
            ws.close(4001, "done")
            return
        ws.send(evt.data)

    def on_close(evt, ws):
        with open(closed_log, "a") as f:
            f.write("%s\n" % evt.code)
    return {"onOpen": on_open, "onMessage": on_message, "onClose": on_close}


app.get("/echo", upgradeWebSocket(echo_events, max_message=100_000))
app.get("/private/echo", upgradeWebSocket(echo_events))
app.get("/trusted", upgradeWebSocket(echo_events, origins=["https://good.example"]))


@app.get("/room/:name")
@upgradeWebSocket
def room(c):
    name = c.req.param("name")
    return {"onOpen": lambda e, ws: (ws.subscribe(name), ws.send("pid:%d" % os.getpid())),
            "onMessage": lambda e, ws: app.publish(name, e.data)}


class RelayLimitTests(unittest.TestCase):
    """the largest message publish() lets through fits one datagram of a stock worker-to-worker channel"""

    def test_largest_relayed_message_fits_and_a_larger_one_is_refused(self):
        from hayabusa import server
        try:
            a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        except (AttributeError, OSError):
            self.skipTest("no SOCK_SEQPACKET here: the relay uses a length-prefixed stream")
        with a, b:
            for x in (a, b):  # as serve() asks; the kernel caps it (net.core.wmem_max, 212992 by default)
                x.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
                x.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
            msg = b"\x01" * server._Hub.RELAY_MAX
            self.assertEqual(a.send(msg), len(msg))
            self.assertEqual(len(b.recv(server._Hub.RELAY_MAX + 8)), len(msg))
        hub = server._Hub.__new__(server._Hub)
        hub.peers = [object()]  # one other worker
        with self.assertRaises(ValueError):
            hub.publish("t", b"x" * server._Hub.RELAY_MAX)
        with self.assertRaises(ValueError):  # was an OverflowError, raised later on the loop
            hub.publish("t" * 70000, b"x")


class FrameLimitTests(unittest.TestCase):
    def ws(self):
        from hayabusa.server import WebSocket, _WSAccept
        hub = type("Hub", (), {"write": lambda self, st, data: self.out.append(data), "out": None,
                               "later": lambda self, *a: False})()
        hub.out = []
        st = type("St", (), {"buf": b""})()
        return WebSocket(st, hub, _WSAccept({}, None, None, 1 << 20)), st, hub

    def test_many_empty_fragments_are_refused(self):
        from hayabusa.server import _WSError
        ws, st, _ = self.ws()
        st.buf = bytes([0x01, 0x80]) + b"\0" * 4 + (bytes([0x00, 0x80]) + b"\0" * 4) * 5000
        with self.assertRaises(_WSError) as e:  # empty pieces never reached max_message: memory grew forever
            ws._feed(st)
        self.assertEqual(e.exception.code, 1009)

    def test_close_reason_is_not_cut_inside_a_character(self):
        ws, _, hub = self.ws()
        ws.close(1000, "é" * 100)
        hub.out[0][4:].decode()  # 2 header bytes, 2 code bytes, then valid UTF-8


# ---------------------------------------------------------------- minimal client
class UnmaskTests(unittest.TestCase):
    """the Rust core's unmask() must equal the Python one for every input"""

    def test_core_equals_python(self):
        from hayabusa import server
        if server._unmask_native is None:
            self.skipTest("hayabusa-core is not installed or HAYABUSA_CORE=0")
        rnd = __import__("random").Random(1)
        for n in [0, 1, 2, 3, 4, 5, 7, 8, 9, 125, 126, 127, 65535, 65536, 65537] + [rnd.randrange(300) for _ in range(300)]:
            mask, data = rnd.randbytes(4), rnd.randbytes(n)
            self.assertEqual(server._unmask_native(mask, data), server._unmask_py(mask, data), n)
        with self.assertRaises(ValueError):
            server._unmask_native(b"abc", b"x")


class Client:
    def __init__(self, case, path, headers=None, port=PORT, key=None, raw_response=False):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=5)
        case.addCleanup(self.s.close)
        self.key = key or base64.b64encode(os.urandom(16)).decode()
        h = {"Host": "127.0.0.1:%d" % port, "Upgrade": "websocket", "Connection": "Upgrade",
             "Sec-WebSocket-Key": self.key, "Sec-WebSocket-Version": "13"}
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        self.s.sendall(("GET %s HTTP/1.1\r\n" % path + "".join("%s: %s\r\n" % kv for kv in h.items()) + "\r\n").encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            d = self.s.recv(4096)
            if not d:
                break
            resp += d
        self.head, _, self.buf = resp.partition(b"\r\n\r\n")
        self.status = int(self.head.split(b" ")[1]) if self.head else None

    def send(self, payload, op=None, fin=True, mask=True, rsv=0):
        if isinstance(payload, str):
            payload, op = payload.encode(), 1 if op is None else op
        op = 2 if op is None else op
        n = len(payload)
        hdr = bytes(((0x80 if fin else 0) | rsv | op,))
        mbit = 0x80 if mask else 0
        if n < 126:
            hdr += bytes((mbit | n,))
        elif n < 65536:
            hdr += bytes((mbit | 126,)) + struct.pack("!H", n)
        else:
            hdr += bytes((mbit | 127,)) + struct.pack("!Q", n)
        if mask:
            m = os.urandom(4)
            payload = bytes(b ^ m[i % 4] for i, b in enumerate(payload)) if n < 4096 else \
                (int.from_bytes(payload, "little") ^ int.from_bytes((m * (n // 4 + 1))[:n], "little")).to_bytes(n, "little")
            hdr += m
        self.s.sendall(hdr + payload)

    def _need(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d:
                raise ConnectionError("closed")
            self.buf += d

    def recv(self, auto_pong=True):
        """-> (opcode, payload)"""
        while True:
            self._need(2)
            b0, b1 = self.buf[0], self.buf[1]
            n, h = b1 & 0x7F, 2
            if n == 126:
                self._need(4)
                n, h = struct.unpack("!H", self.buf[2:4])[0], 4
            elif n == 127:
                self._need(10)
                n, h = struct.unpack("!Q", self.buf[2:10])[0], 10
            self._need(h + n)
            op, payload = b0 & 0x0F, self.buf[h:h + n]
            self.buf = self.buf[h + n:]
            if op == 9 and auto_pong:
                self.send(payload, op=10)
                continue
            return op, payload

    def text(self):
        op, p = self.recv()
        return p.decode() if op == 1 else (op, p)

    def close_code(self):
        op, p = self.recv()
        assert op == 8, (op, p)
        return struct.unpack("!H", p[:2])[0] if len(p) >= 2 else None

    def eof(self, timeout=3):
        self.s.settimeout(timeout)
        try:
            while True:
                if not self.s.recv(65536):
                    return True
        except (ConnectionError, OSError):
            return True
        except socket.timeout:
            return False


def start_server(port, **opts):
    pid = os.fork()
    if pid == 0:
        with child_process():
            os.setsid()
            import logging
            logging.getLogger("hayabusa").setLevel(logging.CRITICAL)
            serve(app, port=port, **opts)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port)).close()
            return pid
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


class WebSockets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pid = start_server(PORT, workers=2, idle_timeout=1, ws_ping=1, ws_max_pending=64 * 1024)

    @classmethod
    def tearDownClass(cls):
        os.kill(cls.pid, signal.SIGTERM)
        os.waitpid(cls.pid, 0)

    def ws(self, path="/echo", **kw):
        c = Client(self, path, **kw)
        self.assertEqual(c.status, 101, c.head)
        self.assertTrue(c.text().startswith("pid:"))
        return c

    def test_handshake_accept_value(self):
        c = Client(self, "/echo", key="dGhlIHNhbXBsZSBub25jZQ==")  # the example from RFC 6455 section 1.3
        self.assertIn(b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", c.head)

    def test_echo_text_binary_large_fragmented(self):
        c = self.ws()
        c.send("héllo")
        self.assertEqual(c.text(), "héllo")
        c.send(b"\x00\x01\xff")
        self.assertEqual(c.recv(), (2, b"\x00\x01\xff"))
        c.send("")
        self.assertEqual(c.text(), "")
        big = os.urandom(70_000)  # needs the 64-bit length form
        c.send(big)
        self.assertEqual(c.recv(), (2, big))
        c.send("frag", fin=False)
        c.send(b"", op=9)                       # a ping may arrive between fragments
        self.assertEqual(c.recv(auto_pong=False)[0], 10)
        c.send(b"men", op=0, fin=False)
        c.send(b"ted", op=0, fin=True)
        self.assertEqual(c.text(), "fragmented")

    def test_close_handshake(self):
        c = self.ws()
        open(closed_log, "w").close()
        c.send(struct.pack("!H", 1000) + b"done", op=8)
        self.assertEqual(c.close_code(), 1000)
        self.assertTrue(c.eof())
        time.sleep(0.2)
        self.assertIn("1000", Path(closed_log).read_text())
        c = self.ws()
        c.send("bye")                            # server-initiated close
        self.assertEqual(c.close_code(), 4000)

    def test_writes_of_one_turn_keep_their_order(self):
        c = self.ws()
        c.send("order")
        self.assertEqual([c.text(), c.text(), c.text(), c.close_code()], ["1", "2", "3", 4001])
        c = self.ws()  # an echo and the client's close arrive together: the echo must not be lost
        m = b"\x00\x00\x00\x00"
        c.s.sendall(b"\x81\x82" + m + b"hi" + b"\x88\x82" + m + struct.pack("!H", 1000))
        self.assertEqual([c.text(), c.close_code()], ["hi", 1000])
        self.assertTrue(c.eof())

    def test_protocol_errors(self):
        cases = [(dict(mask=False), 1002), (dict(rsv=0x40), 1002), (dict(payload=b"x" * 100_001), 1009),
                 (dict(payload=b"\xff\xfe", op=1), 1007), (dict(payload=struct.pack("!H", 999), op=8), 1002),
                 (dict(payload=b"orphan", op=0), 1002)]
        for kw, code in cases:
            c = self.ws()
            payload = kw.pop("payload", "x")
            c.send(payload, **kw)
            self.assertEqual(c.close_code(), code, kw)
            self.assertTrue(c.eof())

    def test_handler_error_closes_1011(self):
        c = self.ws()
        c.send("boom")
        self.assertEqual(c.close_code(), 1011)

    def test_handshake_rejections(self):
        self.assertEqual(Client(self, "/echo", headers={"Sec-WebSocket-Key": None}).status, 400)
        self.assertEqual(Client(self, "/echo", headers={"Sec-WebSocket-Key": "short"}).status, 400)
        self.assertEqual(Client(self, "/echo", headers={"Sec-WebSocket-Version": "8"}).status, 426)
        self.assertEqual(Client(self, "/echo", headers={"Upgrade": None}).status, 426)
        self.assertEqual(Client(self, "/echo", headers={"Origin": "https://evil.example"}).status, 403)
        self.assertEqual(Client(self, "/echo", headers={"Origin": "http://127.0.0.1:%d" % PORT}).status, 101)  # same origin
        self.assertEqual(Client(self, "/trusted", headers={"Origin": "https://good.example"}).status, 101)
        self.assertEqual(Client(self, "/trusted", headers={"Origin": "http://127.0.0.1:%d" % PORT}).status, 403)
        self.assertEqual(Client(self, "/private/echo").status, 401)  # middleware runs before the upgrade
        self.assertEqual(Client(self, "/private/echo?token=ok").status, 101)

    def test_send_from_background_thread(self):
        c = self.ws()
        c.send("push")
        self.assertEqual([c.text() for _ in range(3)], ["pushed 0", "pushed 1", "pushed 2"])

    def test_publish_and_subscribe_from_thread(self):
        c = self.ws()
        c.send("bigpub")
        self.assertEqual([c.text() for _ in range(3)], ["refused", "via thread", "end"])
        c.send("still here")
        self.assertEqual(c.text(), "still here")

    def test_pubsub_across_workers(self):
        clients, pids = [], set()
        while len(pids) < 2 and len(clients) < 300:  # until both workers hold sockets (a shared accept socket
            c = Client(self, "/room/lobby")                 # on the Windows path can favour one worker)
            pids.add(c.text())
            clients.append(c)
        self.assertEqual(len(pids), 2, "expected both workers to hold sockets")
        time.sleep(0.2)
        clients[0].send("hello room")
        for c in clients:
            self.assertEqual(c.text(), "hello room")
        other = Client(self, "/room/other")
        other.text()
        clients[1].send("only lobby")
        for c in clients:
            self.assertEqual(c.text(), "only lobby")
        other.s.settimeout(0.5)
        with self.assertRaises(socket.timeout):
            other.recv()

    def test_keepalive_and_dead_peer(self):
        c = self.ws()
        c.s.settimeout(0.2)
        t0, pings = time.time(), 0
        while time.time() - t0 < 3:  # longer than idle_timeout=1: WebSockets are exempt; pings keep it alive
            try:
                op, _ = c.recv(auto_pong=False)
                if op == 9:
                    pings += 1
                    c.send(b"", op=10)  # what a browser does automatically
            except socket.timeout:
                pass
        self.assertGreaterEqual(pings, 1)
        c.s.settimeout(5)
        c.send("still here")
        self.assertEqual(c.text(), "still here")
        dead = self.ws()
        t0 = time.time()
        while True:  # never answer pings
            op, _ = dead.recv(auto_pong=False)
            if op == 9:
                break
        self.assertTrue(dead.eof(timeout=5))
        self.assertLess(time.time() - t0, 4)

    def test_slow_consumer_is_dropped(self):
        slow = Client(self, "/room/flood")
        slow.text()
        slow.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        pub = Client(self, "/room/flood")
        pub.text()
        for _ in range(400):
            pub.send("x" * 1000)  # 400 KB to a client that reads nothing, against a 64 KB queue limit
        time.sleep(0.5)
        self.assertTrue(slow.eof(timeout=3))

    def test_node_client_interop(self):
        js = """
        const ws = new WebSocket("ws://127.0.0.1:%d/echo");
        const got = [];
        ws.onmessage = (e) => { got.push(typeof e.data === "string" ? e.data : "bin");
                                if (got.length === 1) ws.send("from node ✓"); else ws.close(1000, "ok"); };
        ws.onclose = (e) => { console.log(JSON.stringify({got, code: e.code})); };
        ws.onerror = (e) => { console.log(JSON.stringify({error: String(e.message || e)})); };
        """ % PORT
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=10).stdout.strip()
        r = json.loads(out)
        self.assertTrue(r["got"][0].startswith("pid:"))
        self.assertEqual(r["got"][1], "from node ✓")
        self.assertEqual(r["code"], 1000)


class PartialMessages(unittest.TestCase):
    """a message still arriving counts against max_buffered and gets request_timeout, as an upload does"""

    @classmethod
    def setUpClass(cls):
        cls.pid = start_server(PORT + 2, workers=1, request_timeout=1, ws_ping=0.5, max_buffered=300_000)

    @classmethod
    def tearDownClass(cls):
        os.kill(cls.pid, signal.SIGTERM)
        os.waitpid(cls.pid, 0)

    def ws(self):
        c = Client(self, "/echo", port=PORT + 2)
        self.assertEqual(c.status, 101, c.head)
        c.text()  # the greeting
        c.s.settimeout(5)  # fail, not hang, if the server keeps the connection
        return c

    def start_frame(self, c, size, sent):
        c.s.sendall(bytes([0x82, 0x80 | 127]) + size.to_bytes(8, "big") + b"\0" * 4 + b"x" * sent)

    def test_a_trickled_message_is_closed_after_request_timeout(self):
        c = self.ws()
        self.start_frame(c, 95_000, 50_000)
        for _ in range(6):  # one byte at a time kept it "alive" past every ping: its buffer was held forever
            time.sleep(0.4)
            try:
                c.s.sendall(b"x")
            except OSError:
                break
        self.assertEqual(c.close_code(), 1008)

    def test_partial_messages_past_max_buffered_are_closed(self):
        held = [self.ws() for _ in range(4)]
        for c in held:
            self.start_frame(c, 95_000, 90_000)  # 360 KB held in all: over the 300 KB budget
        time.sleep(0.3)
        self.assertIn(1013, [c.close_code() for c in held])
        fresh = self.ws()  # the worker serves on
        fresh.send("hi")
        self.assertEqual(fresh.text(), "hi")


class Shutdown(unittest.TestCase):
    def test_sigterm_sends_1001(self):
        pid = start_server(PORT + 1, workers=1, grace=3)
        c = Client(self, "/echo", port=PORT + 1)
        c.text()
        os.kill(pid, signal.SIGTERM)
        self.assertEqual(c.close_code(), 1001)
        c.send(struct.pack("!H", 1001), op=8)
        os.waitpid(pid, 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
