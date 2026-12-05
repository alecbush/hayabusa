"""Fuzz hayabusa's HTTP/1.1 request parser.
    python3 fuzz_parser.py [seconds] [seed]

Oracles, per generated input:
  1. _process never raises, and every response it emits is well-formed and correctly framed.
  2. Feeding the bytes in random fragments yields the same responses as feeding them at once.
  3. Differential vs h11 (strict reference parser): when both accept a request, the request
     boundaries, method, target and body must match exactly. Any mismatch is a smuggling risk.
     Inputs we accept but h11 rejects are counted by h11's reason and must be benign.
  4. With hayabusa_core installed: the same bytes through the Rust fast path and a real socket give
     the same response, requests and close decision as the Python parser alone.
"""
import random
import re
import socket
import sys
import time
from collections import Counter

import h11

from hayabusa import server
from hayabusa.server import Hayabusa, _Conn


class Probe(Hayabusa):
    """records exactly what the parser handed to the app"""

    def __init__(self):
        super().__init__()
        self.seen = []

    def _dispatch(self, method, target):
        return (target,)

    def _run(self, route, method, head, body):
        self.seen.append((method, route[0], body))
        return 200, b"ok", server._TEXT, b""


SEEDS = [
    b"GET / HTTP/1.1\r\nHost: a\r\n\r\n",
    b"GET /x?y=1 HTTP/1.1\r\nHost: a\r\nAccept: */*\r\n\r\nGET /2 HTTP/1.1\r\nHost: a\r\n\r\n",
    b"POST /p HTTP/1.1\r\nHost: a\r\nContent-Length: 5\r\n\r\nhelloGET / HTTP/1.1\r\nHost: a\r\n\r\n",
    b"POST /c HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n3;x=y\r\nabc\r\n0\r\nT: 1\r\n\r\n",
    b"PUT /u HTTP/1.1\r\nHost: a\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
    b"GET / HTTP/1.0\r\nConnection: keep-alive\r\n\r\nGET / HTTP/1.1\r\nHost: a\r\n\r\n",
    b"POST /e HTTP/1.1\r\nHost: a\r\nExpect: 100-continue\r\nContent-Length: 3\r\n\r\nabc",
]
TOKENS = [b"\r\n", b"\n", b"\r", b" ", b"\t", b":", b";", b",", b"0", b"1", b"5", b"ff", b"-1", b"+5", b"0x5",
          b"\x00", b"\xff", b"\x7f", b"chunked", b"gzip, chunked", b"Content-Length: ", b"Content-Length : ",
          b"content-length:", b"Transfer-Encoding: ", b"transfer-encoding : ", b"Transfer-Encoding:\tchunked",
          b"99999999999999999999", b"Connection: close", b"HTTP/1.1", b"HTTP/1.0", b"GET ", b"/", b"%00",
          b"\r\n\r\n", b"\r\n ", b"Host: b\r\n", b"Expect: 100-continue\r\n", b"0\r\n\r\n", b"A" * 300]


def mutate(rng, data):
    data = bytearray(data)
    for _ in range(rng.randint(1, 6)):
        op = rng.random()
        pos = rng.randint(0, len(data))
        if op < 0.30:
            data[pos:pos] = rng.choice(TOKENS)
        elif op < 0.50 and data:
            del data[pos:pos + rng.randint(1, 8)]
        elif op < 0.65 and data:
            data[min(pos, len(data) - 1)] = rng.randrange(256)
        elif op < 0.80:
            a = rng.randint(0, len(data))
            data[pos:pos] = data[a:a + rng.randint(1, 40)]
        elif op < 0.90:
            data += rng.choice(SEEDS)
        else:
            m = re.search(rb"Content-Length: (\d+)", bytes(data))
            if m:
                data[m.start(1):m.end(1)] = str(int(m.group(1)) + rng.choice([-2, -1, 1, 2, 100])).encode()
    return bytes(data)


def ours(data, pieces):
    app = Probe()
    app._logbuf = []
    st = _Conn()
    out, closed = [], False
    for piece in pieces(data):
        st.buf += piece
        o, closed = app._process(st)
        out.append(o)
        if closed:
            break
    return b"".join(out), app.seen, closed


def via_core(data):
    """oracle 4: one read by hayabusa_core.Fast; whatever it hands back goes on through _process"""
    app = Probe()
    app._logbuf = []
    a, b = socket.socketpair()
    try:
        a.sendall(data)
        b.setblocking(False)
        r = server._Fast(app._fast, app.max_header, app.max_headers, app.max_body)(b.fileno())
        if r is None:  # answered by the fast path
            a.setblocking(False)
            return a.recv(1 << 16), app.seen, False, True
        if type(r) is tuple:
            return r[0], app.seen, r[3], True
        st = _Conn()
        st.buf = r
        out, closed = app._process(st)
        return out, app.seen, closed, False
    finally:
        a.close()
        b.close()


RESP = re.compile(rb"HTTP/1\.1 (\d{3}) [^\r\n]*\r\n((?:[^\r\n]+\r\n)*)\r\n")


def check_responses(raw):
    """oracle 1: every response is well-formed and framed; returns the list of statuses"""
    statuses, p = [], 0
    while p < len(raw):
        m = RESP.match(raw, p)
        assert m, "malformed response at %d: %r" % (p, raw[p:p + 80])
        status = int(m.group(1))
        headers = m.group(2).lower()
        p = m.end()
        cl = re.search(rb"content-length: (\d+)\r\n", headers)
        if status < 200 or status in (204, 304):
            assert not cl, "content-length on %d" % status
        else:
            assert cl, "no content-length on %d" % status
            p += int(cl.group(1))
            assert p <= len(raw), "body shorter than content-length"
        statuses.append(status)
    return statuses


def h11_requests(data):
    """-> (list of (method, target, body), error reason or None)"""
    conn = h11.Connection(h11.SERVER, max_incomplete_event_size=16 * 1024)
    conn.receive_data(data)
    conn.receive_data(b"")  # EOF: everything has arrived
    reqs, cur, body = [], None, []
    while True:
        try:
            ev = conn.next_event()
        except h11.RemoteProtocolError as e:
            return reqs, str(e)
        if ev is h11.NEED_DATA or ev is h11.PAUSED or isinstance(ev, h11.ConnectionClosed):
            if ev is h11.PAUSED and conn.their_state is h11.DONE and conn.our_state is h11.DONE:
                conn.start_next_cycle()
                continue
            return reqs, None
        if isinstance(ev, h11.Request):
            cur, body = ev, []
        elif isinstance(ev, h11.Data):
            body.append(ev.data)
        elif isinstance(ev, h11.EndOfMessage):
            reqs.append((cur.method, cur.target, b"".join(body)))
            if conn.their_state is h11.MUST_CLOSE:
                return reqs, None
            conn.send(h11.Response(status_code=200, headers=[("Content-Length", "0")]))
            conn.send(h11.EndOfMessage())
            if conn.our_state is h11.MUST_CLOSE:
                return reqs, None
            conn.start_next_cycle()


def run(seconds=60, seed=1):
    rng = random.Random(seed)
    stats = Counter()
    benign = Counter()
    samples = {}
    deadline = time.time() + seconds
    n = 0
    whole = lambda d: [d]

    def frag(d):
        out, p = [], 0
        while p < len(d):
            k = rng.randint(1, 12)
            out.append(d[p:p + k])
            p += k
        return out or [b""]

    while time.time() < deadline:
        n += 1
        data = mutate(rng, rng.choice(SEEDS)) if rng.random() < 0.95 else bytes(rng.randrange(256) for _ in range(rng.randint(0, 200)))
        try:
            raw1, seen1, _closed1 = ours(data, whole)
            check_responses(raw1)
            raw2, seen2, _ = ours(data, frag)
            strip = lambda r: re.sub(rb"HTTP/1\.1 100 Continue\r\n\r\n", b"", r)
            d1 = re.sub(rb"Date: [^\r]+", b"", strip(raw1))
            d2 = re.sub(rb"Date: [^\r]+", b"", strip(raw2))
            assert d1 == d2 and seen1 == seen2, "fragmented feed differs"
            if server._Fast is not None and 0 < len(data) < 60000:
                raw3, seen3, closed3, took = via_core(data)
                assert (re.sub(rb"Date: [^\r]+", b"", raw3), seen3, closed3) == (re.sub(rb"Date: [^\r]+", b"", raw1), seen1, _closed1), \
                    "Rust fast path differs: %r" % raw3
                stats["answered by the Rust fast path"] += took
        except Exception as e:
            print("FAIL (%s) on input %r" % (e, data))
            return 1
        hreqs, herr = h11_requests(data)
        k = min(len(seen1), len(hreqs))
        for i in range(k):
            m1, t1, b1 = seen1[i]
            m2, t2, b2 = hreqs[i]
            if (m1, t1, b1) != (m2, t2, b2):
                print("FRAMING MISMATCH #%d\n input %r\n ours %r\n h11  %r" % (i, data, seen1[i], hreqs[i]))
                return 1
        if len(seen1) > len(hreqs) and herr:
            key = re.sub(r"[0-9]+|'.*?'|b'.*", "_", herr)[:60]
            benign[key] += 1
            if benign[key] <= 2:
                samples.setdefault(key, []).append((data, seen1[len(hreqs)]))
        stats["requests seen"] += len(seen1)
        stats["inputs"] += 1
    print("%d inputs, %d requests parsed, 0 crashes, 0 framing mismatches vs h11" % (stats["inputs"], stats["requests seen"]))
    if server._Fast is not None:
        print("Rust fast path: answered %d inputs itself, 0 differences from the Python parser" % stats["answered by the Rust fast path"])
    if benign:
        print("accepted by us, rejected by h11 (review these):")
        for k, v in benign.most_common():
            print("  %6d  %s" % (v, k))
            if "Host" not in k:
                for d, r in samples.get(k, []):
                    print("          e.g. we parsed %r from %r" % (r[:2], d[:160]))
    return 0


if __name__ == "__main__":
    sys.exit(run(float(sys.argv[1]) if len(sys.argv) > 1 else 60, int(sys.argv[2]) if len(sys.argv) > 2 else 1))
