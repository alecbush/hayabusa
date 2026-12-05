"""Chat load generator: N clients in R rooms, each sending M msgs/s; measures delivery rate and latency.
    python3 ws_bench.py --clients 1000 --rooms 50 --rate 1 --seconds 10 [--port 3000] [--procs 2]"""
import argparse, base64, multiprocessing as mp, os, selectors, socket, tempfile, time
START_FILE = os.path.join(tempfile.gettempdir(), "ws_bench_start")

def handshake(port, path):
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    key = base64.b64encode(os.urandom(16))
    s.sendall(b"GET %s HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
              b"Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path.encode(), key))
    buf = b""
    while b"\r\n\r\n" not in buf:
        d = s.recv(4096)
        if not d:
            raise ConnectionError("handshake failed")
        buf += d
    head, _, rest = buf.partition(b"\r\n\r\n")
    if not head.startswith(b"HTTP/1.1 101"):
        raise ConnectionError(head[:60])
    s.setblocking(False)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s, rest

def frame(text):
    p = text.encode()
    m = os.urandom(4)
    n = len(p)
    masked = (int.from_bytes(p, "little") ^ int.from_bytes((m * (n // 4 + 1))[:n], "little")).to_bytes(n, "little")
    return bytes((0x81, 0x80 | n)) + m + masked  # chat lines < 126 bytes

def worker(idx, a, q):
    sel = selectors.DefaultSelector()
    conns = []
    for i in range(idx, a.clients, a.procs):
        s, rest = handshake(a.port, "/ws/room%d?name=u%d" % (i % a.rooms, i))
        c = {"s": s, "buf": rest}
        conns.append(c)
        sel.register(s, selectors.EVENT_READ, c)
    q.put(("ready", idx))
    start = q_wait(q)
    interval = 1.0 / a.rate
    n = len(conns)
    for k, c in enumerate(conns):  # spread sends evenly over the interval
        c["next"] = start + (k / max(n, 1)) * interval
    sent = recv = 0
    lat = []
    end = start + a.seconds
    stop_at = end + a.drain
    recv_window = None
    marker = b'"text": "t='
    while True:
        now = time.time()
        if now >= stop_at:
            break
        if now >= end and recv_window is None:
            recv_window = recv  # received inside the send window; the rest is backlog draining
        due = (min(c["next"] for c in conns) if conns else end) if now < end else stop_at
        for key, _ in sel.select(max(0.0, min(due, end) - now)):
            c = key.data
            try:
                d = c["s"].recv(262144)
            except BlockingIOError:
                continue
            if not d:
                raise SystemExit("server closed a connection")
            buf = c["buf"] + d
            p = 0
            t_now = time.time()
            while len(buf) - p >= 2:
                ln, h = buf[p + 1] & 0x7F, 2
                if ln == 126:
                    if len(buf) - p < 4:
                        break
                    ln, h = int.from_bytes(buf[p + 2:p + 4], "big"), 4
                if len(buf) - p < h + ln:
                    break
                payload = buf[p + h:p + h + ln]
                p += h + ln
                j = payload.find(marker)
                if j >= 0:
                    recv += 1
                    if recv % 7 == 0 and t_now < end:  # sample latencies inside the window
                        lat.append(t_now - float(payload[j + len(marker):payload.index(b'"', j + len(marker))]))
            c["buf"] = buf[p:]
        now = time.time()
        for c in (conns if now < end else ()):
            if c["next"] <= now:
                try:
                    c["s"].send(frame("t=%.6f" % now))
                    sent += 1
                except BlockingIOError:
                    pass
                c["next"] += interval
    q.put(("done", sent, recv_window if recv_window is not None else recv, recv, lat))

def q_wait(q):
    while True:
        try:
            return float(open(START_FILE).read())
        except (OSError, ValueError):
            time.sleep(0.01)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--clients", type=int, default=1000)
    ap.add_argument("--rooms", type=int, default=50)
    ap.add_argument("--rate", type=float, default=1.0, help="messages per second per client")
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--port", type=int, default=3000)
    ap.add_argument("--procs", type=int, default=2)
    ap.add_argument("--drain", type=float, default=4, help="seconds to keep reading after sending stops")
    a = ap.parse_args()
    try:
        os.remove(START_FILE)
    except FileNotFoundError:
        pass
    q = mp.Queue()
    ps = [mp.Process(target=worker, args=(i, a, q)) for i in range(a.procs)]
    [p.start() for p in ps]
    for _ in ps:
        q.get(timeout=120)  # a client process that crashed never reports: fail instead of hanging
    time.sleep(1)  # let joins settle
    open(START_FILE, "w").write(str(time.time() + 0.5))
    sent = recv = total = 0
    lat = []
    for _ in ps:
        _, s, r, t, l = q.get(timeout=a.seconds + a.drain + 60)
        sent, recv, total, lat = sent + s, recv + r, total + t, lat + l
    [p.join() for p in ps]
    lat.sort()
    pct = lambda x: lat[min(len(lat) - 1, int(len(lat) * x))] * 1000 if lat else float("nan")
    expected = int(sent * (a.clients / a.rooms))
    print("%5d clients %3d/room %4g msg/s each | in %6d/s  out %7d/s | p50 %6.1f ms  p99 %7.1f ms | lost %d of %d" % (
        a.clients, a.clients // a.rooms, a.rate, sent / a.seconds, recv / a.seconds, pct(0.5), pct(0.99),
        expected - total, expected))
