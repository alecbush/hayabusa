"""Many concurrent slow outbound calls (an AI API, say) must not block each other or fast routes.

    python bench/slow_calls.py [concurrent=500] [upstream_seconds=2] [threads=default] [workers=2]
    python bench/slow_calls.py app [threads] [workers]     # the app alone, e.g. in a small container;
    EXTERNAL=1 python bench/slow_calls.py ...              # then this drives an app that is already running

Starts a fake upstream that answers after upstream_seconds, a Hayabusa app whose @threaded /ai handler
calls it with urllib, then fires `concurrent` /ai requests at once while a probe times the inline /fast
route. Prints how long the whole batch took (ideal: about upstream_seconds) and /fast latency meanwhile.
"""
import http.client
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_ONLY = sys.argv[1:2] == ["app"]
if APP_ONLY:
    sys.argv[1:2] = ["0", "0"]
N = int(sys.argv[1]) if len(sys.argv) > 1 else 500
DELAY = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
THREADS = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] != "default" else None
WORKERS = int(sys.argv[4]) if len(sys.argv) > 4 else 2
UP, APP = 8091, 8090

APP_SRC = r'''
import json, sys, urllib.request
from hayabusa import Hayabusa, threaded
app = Hayabusa()
app.get("/fast", lambda c: c.text("ok"))

@app.post("/ai")
@threaded
def ai(c):
    prompt = c.req.json()["prompt"]
    req = urllib.request.Request("http://127.0.0.1:%d/v1", data=json.dumps({"prompt": prompt}).encode())
    with urllib.request.urlopen(req, timeout=120) as r:
        return c.json(json.loads(r.read()))

app.listen(port=%d, host="127.0.0.1", workers=%d%s)
''' % (UP, APP, WORKERS, ", threads=" + THREADS if THREADS else "")


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        time.sleep(DELAY)
        out = json.dumps({"reply": "echo " + json.loads(body)["prompt"]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


def call(i, results):
    t = time.monotonic()
    try:
        h = http.client.HTTPConnection("127.0.0.1", APP, timeout=120)
        h.request("POST", "/ai", json.dumps({"prompt": "p%d" % i}), {"Content-Type": "application/json"})
        r = h.getresponse()
        body = r.read()
        ok = r.status == 200 and json.loads(body)["reply"] == "echo p%d" % i
        results.append((ok, time.monotonic() - t, r.status))
    except Exception as e:
        results.append((False, time.monotonic() - t, repr(e)))


def main():
    ThreadingHTTPServer.request_queue_size = 4096
    up = ThreadingHTTPServer(("127.0.0.1", UP), Upstream)
    up.daemon_threads = True
    threading.Thread(target=up.serve_forever, daemon=True).start()
    proc = None if os.environ.get("EXTERNAL") else subprocess.Popen(
        [sys.executable, "-c", APP_SRC], stderr=open(os.environ.get("APP_LOG", os.devnull), "w"), start_new_session=True)
    try:
        for _ in range(100):
            try:
                h = http.client.HTTPConnection("127.0.0.1", APP, timeout=1)
                h.request("GET", "/fast")
                h.getresponse().read()
                break
            except OSError:
                time.sleep(0.1)
        results, fast, stop = [], [], [False]

        def probe():
            h = http.client.HTTPConnection("127.0.0.1", APP, timeout=10)
            while not stop[0]:
                t = time.monotonic()
                h.request("GET", "/fast")
                h.getresponse().read()
                fast.append(time.monotonic() - t)
                time.sleep(0.005)
        p = threading.Thread(target=probe)
        p.start()
        t0 = time.monotonic()
        ts = [threading.Thread(target=call, args=(i, results)) for i in range(N)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        wall = time.monotonic() - t0
        stop[0] = True
        p.join()
        ok = sum(1 for r in results if r[0])
        lat = sorted(r[1] for r in results)
        fast.sort()
        print("threads=%s workers=%d: %d/%d ok, batch %.1fs (upstream %.1fs), /ai p50 %.1fs max %.1fs, "
              "/fast p50 %.1fms p99 %.1fms max %.1fms" % (
                  THREADS or "default", WORKERS, ok, N, wall, DELAY, statistics.median(lat), lat[-1],
                  statistics.median(fast) * 1e3, fast[int(len(fast) * .99)] * 1e3, fast[-1] * 1e3))
        bad = [r[2] for r in results if not r[0]]
        if bad:
            print("failures:", sorted(set(map(str, bad)))[:5])
    finally:
        if proc:
            os.killpg(proc.pid, 9)


if __name__ == "__main__":
    if APP_ONLY:
        exec(APP_SRC)
    else:
        main()
