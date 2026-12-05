"""Soak test: mixed traffic against app_hayabusa's app (+ a streaming route), sampling worker health.
    python3 soak.py [seconds]          (needs Postgres on :5433)

Traffic: keep-alive JSON, authed Postgres reads and writes, connection-per-request, fuzzed malformed
requests, slowloris clients, server-sent-event consumers. Every 30 s it records each worker's RSS
and open fds, and the worker pids (a changed pid = a crash and restart)."""
import os
import random
import re
import signal
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.join(HERE, "..", "bench")
sys.path.insert(0, BENCH)

import fuzz_parser  # noqa: E402
import real  # noqa: E402

PORT = 8040
DUR = float(sys.argv[1]) if len(sys.argv) > 1 else 480
stop = threading.Event()
counts = {"malformed_sent": 0, "malformed_bad_reply": 0, "sse_ok": 0, "sse_bad": 0, "slowloris_408": 0,
          "probe_ok": 0, "probe_fail": 0}
lock = threading.Lock()


def bump(k, n=1):
    with lock:
        counts[k] += n


APP = '''
import sys, time; sys.path.insert(0, %r)
from app_hayabusa import app
import logging; logging.getLogger("hayabusa").setLevel(logging.WARNING)
def sse(c):
    def gen():
        for i in range(20):
            yield "data: %%d\\n\\n" %% i
            time.sleep(0.05)
    return c.stream(gen(), content_type="text/event-stream")
app.get("/sse", sse)
if __name__ == "__main__":
    app.listen(port=%d, workers=2, request_timeout=5, idle_timeout=10)
''' % (BENCH, PORT)


def workers(master):
    try:
        return sorted(int(p) for p in open("/proc/%d/task/%d/children" % (master, master)).read().split())
    except OSError:
        return []


def health(pid):
    try:
        rss = int(re.search(r"VmRSS:\s+(\d+)", open("/proc/%d/status" % pid).read()).group(1))
        return rss, len(os.listdir("/proc/%d/fd" % pid))
    except OSError:
        return None, None


def malformed():
    rng = random.Random(7)
    while not stop.is_set():
        data = fuzz_parser.mutate(rng, rng.choice(fuzz_parser.SEEDS)).replace(b"/c ", b"/api/items ")
        try:
            s = socket.create_connection(("127.0.0.1", PORT), timeout=6)
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            r = b""
            while True:
                d = s.recv(65536)
                if not d:
                    break
                r += d
            s.close()
            bump("malformed_sent")
            if r and not r.startswith(b"HTTP/1.1 "):
                bump("malformed_bad_reply")
        except OSError:
            bump("malformed_sent")


def slowloris():
    while not stop.is_set():
        socks = []
        for _ in range(20):
            try:
                s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
                s.sendall(b"GET /text HTTP/1.1\r\nHost: x\r\n")
                socks.append(s)
            except OSError:
                pass
        for _ in range(12):
            if stop.is_set():
                break
            time.sleep(0.5)
            for s in socks:
                try:
                    s.sendall(b"X-Drip: 1\r\n")
                except OSError:
                    pass
        for s in socks:
            try:
                if s.recv(100).startswith(b"HTTP/1.1 408"):
                    bump("slowloris_408")
            except OSError:
                pass
            s.close()


def sse():
    while not stop.is_set():
        try:
            s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
            s.sendall(b"GET /sse HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            r = b""
            while True:
                d = s.recv(65536)
                if not d:
                    break
                r += d
            s.close()
            bump("sse_ok" if r.count(b"data: ") == 20 and r.endswith(b"0\r\n\r\n") else "sse_bad")
        except OSError:
            bump("sse_bad")


def probe():
    """a well-behaved client: every request must succeed despite everything else going on"""
    while not stop.is_set():
        try:
            s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
            s.sendall(b"GET /json HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            r = s.recv(1000)
            s.close()
            bump("probe_ok" if r.startswith(b"HTTP/1.1 200") else "probe_fail")
        except OSError:
            bump("probe_fail")
        time.sleep(0.05)


def main():
    open("/tmp/soak_app.py", "w").write(APP)
    srv = subprocess.Popen([sys.executable, "/tmp/soak_app.py"], cwd=BENCH, start_new_session=True)
    time.sleep(3)
    env = dict(os.environ, HDR="Authorization: Bearer " + real.make_token())
    secs = str(int(DUR))
    loads = [
        subprocess.Popen([sys.executable, "load.py", str(PORT), "32", secs, "1"], cwd=BENCH,
                         env=dict(env, P="/json"), stdout=subprocess.PIPE),
        subprocess.Popen([sys.executable, "load.py", str(PORT), "16", secs, "1"], cwd=BENCH,
                         env=dict(env, P="/api/items?limit=20"), stdout=subprocess.PIPE),
        subprocess.Popen([sys.executable, "load.py", str(PORT), "8", secs, "1"], cwd=BENCH,
                         env=dict(env, METHOD="POST", P="/api/items", BODY='{"name":"soak","price":1}'),
                         stdout=subprocess.PIPE),
        subprocess.Popen([sys.executable, "load.py", str(PORT), "8", secs, "1"], cwd=BENCH,
                         env=dict(env, P="/text", NOKA="1"), stdout=subprocess.PIPE),
    ]
    threads = [threading.Thread(target=f, daemon=True) for f in (malformed, slowloris, sse, sse, probe)]
    for t in threads:
        t.start()
    first = workers(srv.pid)
    samples = []
    t0 = time.time()
    while time.time() - t0 < DUR:
        ws = workers(srv.pid)
        samples.append((int(time.time() - t0), ws, [health(w) for w in ws]))
        print("t=%4ds workers=%s rss_kb=%s fds=%s" % (samples[-1][0], ws, [h[0] for h in samples[-1][2]],
                                                       [h[1] for h in samples[-1][2]]), flush=True)
        time.sleep(30)
    stop.set()
    results = [p.communicate()[0].decode().strip() for p in loads]
    last = workers(srv.pid)
    os.killpg(srv.pid, signal.SIGTERM)
    code = srv.wait(20)
    print("\nload results (json, db read, db write, new-conn text):", results)
    print("counts:", counts)
    print("worker pids start=%s end=%s restarts=%d" % (first, last, len(set(last) - set(first))))
    rss0 = [h[0] for h in samples[1][2]] if len(samples) > 1 else []
    rss1 = [h[0] for h in samples[-1][2]]
    print("rss after warm-up %s kB, at end %s kB" % (rss0, rss1))
    print("master exit code after SIGTERM:", code)


if __name__ == "__main__":
    main()
