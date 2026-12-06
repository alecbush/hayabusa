"""Benchmark Hayabusa against other Python web frameworks.

    python bench/python/run.py [name-filter ...]      # needs wrk, and `pip install -r bench/python/requirements.txt`

Every server gets 2 worker processes pinned to CPUs 0-1; wrk (2 threads, 64 keep-alive connections)
runs on CPUs 2-3. Each path is measured 3 times for 4 s after a warm-up; the table shows the median
requests/second. Before measuring, each response body is checked, so a server that answers wrongly
(or not at all) is reported as failed instead of fast. Results: stdout and bench/python/results.json.

PY is the interpreter that has the other frameworks installed (default: this one). The plain "hayabusa"
rows run under HAYABUSA_PY (default: this one), which should have no orjson, to show the no-dependency
numbers; the "+ orjson" rows use PY. The "+ Rust core" rows need hayabusa-core (pip install ./core) in
that interpreter; the other hayabusa rows switch it off.
"""
import json
import os
import re
import signal
import statistics
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.environ.get("PY", sys.executable)
HPY = os.environ.get("HAYABUSA_PY", sys.executable)
BIN = os.path.dirname(PY)
PORT = 8000
SECONDS = int(os.environ.get("BENCH_SECONDS", 4))  # length of each of the three measured runs
GUNICORN = [PY, "-m", "gunicorn", "-w", "2", "-b", "127.0.0.1:%d" % PORT, "--log-level", "error"]
UVICORN = [PY, "-m", "uvicorn", "--workers", "2", "--port", str(PORT), "--log-level", "error", "--no-access-log",
           "--loop", "uvloop", "--http", "httptools"]
GRANIAN = [os.path.join(BIN, "granian"), "--workers", "2", "--host", "127.0.0.1", "--port", str(PORT),
           "--log-level", "error"]

# (framework, server, command, extra environment)
SERVERS = [
    ("hayabusa", "built in", [HPY, "run_hayabusa.py"], {"HAYABUSA_CORE": "0"}),
    ("hayabusa + Rust core", "built in", [HPY, "run_hayabusa.py"], {}),
    ("hayabusa, @threaded handlers", "built in", [HPY, "run_hayabusa.py"], {"THREADED": "1", "HAYABUSA_CORE": "0"}),
    ("hayabusa + orjson", "built in", [PY, "run_hayabusa.py"], {"HAYABUSA_CORE": "0"}),
    ("hayabusa + Rust core + orjson", "built in", [PY, "run_hayabusa.py"], {}),
    ("django", "gunicorn gthread", GUNICORN + ["-k", "gthread", "--threads", "8", "wsgi_django:app"], {}),
    ("django", "granian", GRANIAN + ["--interface", "wsgi", "wsgi_django:app"], {}),
    ("flask", "gunicorn gthread", GUNICORN + ["-k", "gthread", "--threads", "8", "wsgi_flask:app"], {}),
    ("flask", "granian", GRANIAN + ["--interface", "wsgi", "wsgi_flask:app"], {}),
    ("falcon", "gunicorn gthread", GUNICORN + ["-k", "gthread", "--threads", "8", "wsgi_falcon:app"], {}),
    ("falcon", "granian", GRANIAN + ["--interface", "wsgi", "wsgi_falcon:app"], {}),
    ("bottle", "gunicorn gthread", GUNICORN + ["-k", "gthread", "--threads", "8", "wsgi_bottle:app"], {}),
    ("bottle", "granian", GRANIAN + ["--interface", "wsgi", "wsgi_bottle:app"], {}),
    ("fastapi", "uvicorn", UVICORN + ["asgi_fastapi:app"], {}),
    ("fastapi", "granian", GRANIAN + ["--interface", "asgi", "--loop", "uvloop", "asgi_fastapi:app"], {}),
    ("starlette", "uvicorn", UVICORN + ["asgi_starlette:app"], {}),
    ("starlette", "granian", GRANIAN + ["--interface", "asgi", "--loop", "uvloop", "asgi_starlette:app"], {}),
    ("litestar", "uvicorn", UVICORN + ["asgi_litestar:app"], {}),
    ("litestar", "granian", GRANIAN + ["--interface", "asgi", "--loop", "uvloop", "asgi_litestar:app"], {}),
    ("blacksheep", "uvicorn", UVICORN + ["asgi_blacksheep:app"], {}),
    ("blacksheep", "granian", GRANIAN + ["--interface", "asgi", "--loop", "uvloop", "asgi_blacksheep:app"], {}),
    ("sanic", "built in", [PY, "run_sanic.py"], {}),
    ("aiohttp", "gunicorn uvloop worker", GUNICORN + ["-k", "aiohttp.GunicornUVLoopWebWorker", "run_aiohttp:app"], {}),
    ("tornado", "built in", [PY, "run_tornado.py"], {}),
    ("robyn", "built in (Rust)", [PY, "run_robyn.py", "--processes", "2", "--workers", "1", "--log-level", "WARN"], {}),
    ("socketify", "built in (C++)", [PY, "run_socketify.py"], {}),
]
CHECKS = {"/text": b"Hello, World!", "/json": b'"Hello, World!"', "/html": b"<td>item20</td>"}


def fetch(path):
    with urllib.request.urlopen("http://127.0.0.1:%d%s" % (PORT, path), timeout=2) as r:
        return r.read()


def wrk(path, seconds):
    out = subprocess.run(["taskset", "-c", "2,3", "wrk", "-t2", "-c64", "-d%ds" % seconds, "--latency",
                          "http://127.0.0.1:%d%s" % (PORT, path)], capture_output=True, text=True).stdout
    rps = re.search(r"Requests/sec:\s+([\d.]+)", out)
    p99 = re.search(r"99%\s+([\d.]+)(us|ms|s)", out)
    bad = re.search(r"Non-2xx or 3xx responses: (\d+)", out) or re.search(r"Socket errors: (.*)", out)
    ms = float(p99.group(1)) * {"us": 0.001, "ms": 1, "s": 1000}[p99.group(2)] if p99 else None
    return (float(rps.group(1)) if rps else 0.0), ms, (bad.group(0) if bad else None)


def measure(name, server, cmd, env, checks=CHECKS):
    """checks: {path: bytes the body must contain, or a function(body) -> bool}; the first path is the ready probe"""
    row = {"framework": name, "server": server}
    if "Rust core" in name and subprocess.run([cmd[0], "-c", "import hayabusa_core"], capture_output=True).returncode:
        row["error"] = "hayabusa_core is not installed"
        return row
    proc = subprocess.Popen(["taskset", "-c", "0,1"] + cmd, cwd=HERE, env=dict(os.environ, **env),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        for _ in range(100):
            try:
                fetch(next(iter(checks)))
                break
            except OSError:
                time.sleep(0.2)
        else:
            row["error"] = "did not start"
            return row
        for path, want in checks.items():
            body = fetch(path)
            if not (want(body) if callable(want) else want in body):
                row["error"] = "wrong body for " + path
                return row
        for path in checks:
            wrk(path, 1)  # warm-up
            runs = [wrk(path, SECONDS) for _ in range(3)]
            row[path] = round(statistics.median(r[0] for r in runs))
            row[path + " p99 ms"] = statistics.median(r[1] for r in runs if r[1] is not None)
            if any(r[2] for r in runs):
                row["error"] = next(r[2] for r in runs if r[2])
        return row
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        time.sleep(1)


def main(servers=SERVERS, checks=CHECKS, out="results.json", before=None):
    """before: called ahead of each server, e.g. to put a database back into the same state"""
    want = sys.argv[1:]
    rows = []
    first = next(iter(checks))
    for name, server, cmd, env in servers:
        if want and not any(w in name for w in want):
            continue
        if before:
            before()
        row = measure(name, server, cmd, env, checks)
        rows.append(row)
        print("%-34s %-24s %s" % (name, server, row.get("error") or "  ".join(
            "%s %7d" % (p, row[p]) for p in checks)), flush=True)
    with open(os.path.join(HERE, out), "w") as f:
        json.dump({"python": sys.version.split()[0], "cpus": os.cpu_count(), "rows": rows}, f, indent=1)
    print("\n| Framework | Server | %s |\n|---|---|%s" % (" | ".join(checks), "---:|" * len(checks)))
    for r in sorted((r for r in rows if first in r), key=lambda r: -r[first]):
        print("| %s | %s | %s |%s" % (r["framework"], r["server"], " | ".join("{:,}".format(r[p]) for p in checks),
                                      " <!-- %s -->" % r["error"] if r.get("error") else ""))
    for r in rows:
        if first not in r:
            print("| %s | %s | failed: %s |" % (r["framework"], r["server"], r["error"]))


if __name__ == "__main__":
    main()
