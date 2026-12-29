"""Linux endurance check for the installed wheel. Run python tests/soak_threaded.py [seconds].
Mix normal traffic with more threaded uploads than the worker can accept. Check response
contents, latency, recovery, worker identity and resident memory after warm-up.
"""
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import statistics
import subprocess
import sys
import time

from hayabusa import Hayabusa, threaded

app = Hayabusa()
app.get("/health", lambda c: c.text("ok"))
app.get("/stats", lambda c: c.json(app.worker_stats()))
app.get("/stream", lambda c: c.stream(iter([b"first", b"last"])))


@app.post("/upload")
@threaded
def upload(c):
    time.sleep(0.05)
    return c.text(str(len(c.req.body)))


def request(port, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST" if body else "GET", path, body)
        reply = conn.getresponse()
        return reply.status, reply.read()
    finally:
        conn.close()


def client(port, path, end):
    body = b"x" * 65536 if path == "/upload" else None
    expected = {"/upload": b"65536", "/health": b"ok", "/stream": b"firstlast"}[path]
    timings, shed = [], 0
    while time.monotonic() < end:
        start = time.monotonic()
        status, data = request(port, path, body)
        if status == 503 and body:
            shed += 1
        elif (status, data) != (200, expected):
            raise RuntimeError((path, status, data[:100]))
        else:
            timings.append(1000 * (time.monotonic() - start))
        time.sleep(0.02)
    return timings, shed


def stats(port):
    snapshot = json.loads(request(port, "/stats")[1])
    pid = snapshot["pid"]
    proc = Path("/proc") / str(pid)
    rss = int((proc / "status").read_text().split("VmRSS:")[1].split()[0])
    print("rss_kib", rss, "fds", len(list((proc / "fd").iterdir())), snapshot, flush=True)
    return pid, rss


def exercise(port, seconds):
    time.sleep(2)
    pid, _ = stats(port)
    samples = []
    end = time.monotonic() + seconds
    with concurrent.futures.ThreadPoolExecutor(14) as pool:
        groups = {path: [pool.submit(client, port, path, end) for _ in range(n)]
                  for path, n in [("/health", 1), ("/stream", 1), ("/upload", 12)]}
        while time.monotonic() < end:
            time.sleep(min(15, max(0, end - time.monotonic())))
            current, rss = stats(port)
            if current != pid:
                raise RuntimeError("worker restarted")
            samples.append(rss)
        total_shed = 0
        for path, futures in groups.items():
            times = [t for f in futures for t in f.result()[0]]
            shed = sum(f.result()[1] for f in futures)
            total_shed += shed
            print(path, "ok", len(times), "shed", shed, "p99_ms", round(statistics.quantiles(times, n=100)[98], 2))
            if path == "/upload" and not shed:
                raise RuntimeError("admission limit was never reached")
    if len(samples) >= 4 and max(samples[2:]) - samples[1] > 16384:
        raise RuntimeError("RSS grew by over 16 MiB after warm-up")
    time.sleep(2)
    final = json.loads(request(port, "/stats")[1])
    if final["pid"] != pid or final["threaded_outstanding"] or final["threaded_body_bytes"]:
        raise RuntimeError(final)
    if final["overload_503_total"] != total_shed:
        raise RuntimeError(("overload count mismatch", final, total_shed))
    if request(port, "/upload", b"ok") != (200, b"2"):
        raise RuntimeError("failed to recover")


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        app.listen(host="127.0.0.1", port=int(sys.argv[2]), workers=1, threads=4, max_queue=4,
                   max_buffered=512 * 1024, metrics_interval=30)
    else:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = subprocess.Popen([sys.executable, __file__, "serve", str(port)], start_new_session=True)
        try:
            exercise(port, int(sys.argv[1]) if len(sys.argv) > 1 else 480)
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(15)
                except subprocess.TimeoutExpired:
                    os.killpg(server.pid, signal.SIGKILL)
                    server.wait()
            if server.returncode:
                raise RuntimeError("server exit %d" % server.returncode)
