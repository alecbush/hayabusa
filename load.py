"""epoll load generator: load.py port conns seconds procs [pipeline]
env: P=/path  NOKA=1 -> new TCP connection per request (for servers that always send Connection: close)"""
import os, select, socket, sys, time
port, conns, secs, procs = map(int, sys.argv[1:5])
depth = int(sys.argv[5]) if len(sys.argv) > 5 else 1
noka = os.environ.get("NOKA") == "1"
HOST = os.environ.get("HOST", "127.0.0.1")
path = os.environ.get("P", "/")
method = os.environ.get("METHOD", "GET").encode()
hdr = os.environ.get("HDR", "").encode()  # extra header lines, "\r\n"-separated
body = os.environ.get("BODY", "").encode()
cl = b"Content-Length: %d\r\n" % len(body) if body else b""
req = (b"%s %s HTTP/1.1\r\nHost: x\r\n%s%s\r\n%s" % (method, path.encode(), hdr + b"\r\n" if hdr else b"", cl, body)) * depth

def connect():
    s = socket.create_connection((HOST, port))
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s

def probe():  # exact byte size of one response, read until server closes or goes quiet
    pr = connect(); pr.send(req[:len(req) // depth]); pr.settimeout(.3); n = 0
    try:
        while True:
            d = pr.recv(65536)
            if not d: break
            n += len(d)
    except socket.timeout: pass
    pr.close(); return n
RSZ = probe()

def run():
    ep = select.epoll(); cs = {}
    def add():
        s = connect(); cs[s.fileno()] = [s, 0]; ep.register(s.fileno(), select.EPOLLIN); s.send(req)
    for _ in range(conns // procs): add()
    done = 0; end = time.time() + secs
    while time.time() < end:
        for fd, _ in ep.poll(0.2):
            c = cs[fd]; s = c[0]
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
            d = s.recv(65536)
            if not d:  # server closed: count a finished response, then reconnect
                if c[1] >= RSZ * depth: done += depth
                ep.unregister(fd); s.close(); del cs[fd]; add(); continue
            c[1] += len(d)
            if c[1] >= RSZ * depth:
                if noka:
                    done += depth; ep.unregister(fd); s.close(); del cs[fd]; add(); continue
                n = c[1] // RSZ; done += n; c[1] -= n * RSZ
                if c[1] == 0: s.send(req)
    return done
rs = []
for _ in range(procs):
    r, w = os.pipe()
    if os.fork() == 0:
        os.write(w, str(run()).encode()); os._exit(0)
    rs.append(r)
print(f"{sum(int(os.read(r, 32)) for r in rs)/secs:,.0f} req/s")
