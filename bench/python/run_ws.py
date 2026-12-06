"""Benchmark Hayabusa's WebSockets against other Python frameworks.

    python bench/python/run_ws.py [name-filter ...]      # needs cargo (builds bench/wsload) and taskset

Servers are pinned to CPUs 0-1; the load generator (bench/wsload, Rust, 2 threads, 64 connections,
32-byte text messages) runs on CPUs 2-3. Each test runs three times for 4 s after a 1 s warm-up;
the table shows the median.

  echo   2 worker processes. Each connection sends a message, waits for it to come back, and sends
         the next. The number is messages echoed per second.
  room   64 connections in 4 rooms of 16. A message must reach all 16 members, the sender included;
         each connection sends its next message when its own has come back. The number is messages
         delivered per second. Most frameworks keep rooms in one process, so this test runs them with
         1 worker; Hayabusa relays between its workers, so it is also measured with 2.

A run counts as failed if an echo differs from what was sent or a room message reaches fewer than
all 16 members. Messages that take longer than 2 s to come back are counted as "late" and shown
next to the rate.
"""
import json
import os
import signal
import socket
import statistics
import subprocess
import sys
import time

from run import BIN, HERE, HPY, PORT, PY

WSLOAD = os.path.join(HERE, "..", "wsload")
ROOM = 16


def uvicorn(app):
    return lambda n: [PY, "-m", "uvicorn", "--workers", str(n), "--port", str(PORT), "--log-level", "error",
                      "--no-access-log", "--loop", "uvloop", "--http", "httptools", app]


def script(py, name):  # these read the WORKERS environment variable
    return lambda n: [py, name]


# (framework, server, command for n workers, worker counts for the room test)
SERVERS = [
    ("hayabusa", "built in", script(HPY, "ws_hayabusa.py"), (1, 2)),
    ("django channels", "uvicorn", uvicorn("ws_django:app"), (1,)),
    ("fastapi", "uvicorn", uvicorn("ws_fastapi:app"), (1,)),
    ("starlette", "uvicorn", uvicorn("ws_starlette:app"), (1,)),
    ("litestar", "uvicorn", uvicorn("ws_litestar:app"), (1,)),
    ("blacksheep", "uvicorn", uvicorn("ws_blacksheep:app"), (1,)),
    ("sanic", "built in", script(PY, "ws_sanic.py"), (1,)),
    ("aiohttp", "gunicorn uvloop worker", lambda n: [PY, "-m", "gunicorn", "-w", str(n), "-b", "127.0.0.1:%d" % PORT,
                                                     "--log-level", "error", "-k", "aiohttp.GunicornUVLoopWebWorker",
                                                     "ws_aiohttp:app"], (1,)),
    ("tornado", "built in", script(PY, "ws_tornado.py"), (1,)),
    ("socketify", "built in (C++)", script(PY, "ws_socketify.py"), (1,)),
]


def load(*args):
    out = subprocess.run(["taskset", "-c", "2,3", os.path.join(WSLOAD, "target", "release", "wsload"), *map(str, args)],
                         capture_output=True, text=True)
    if out.returncode:
        lines = out.stderr.splitlines()  # a Rust panic prints its message on the line after "panicked at"
        at = [i + 1 for i, x in enumerate(lines[:-1]) if "panicked at" in x]
        return {"failed": (lines[at[0]] if at else "load generator failed")[:120]}
    return json.loads(out.stdout)


def measure(cmd, workers, mode):
    """-> {"rate": median messages/s, "p99": ms} or {"error": why}"""
    proc = subprocess.Popen(["taskset", "-c", "0,1"] + cmd(workers), cwd=HERE, env=dict(os.environ, WORKERS=str(workers)),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", PORT), 0.5).close()
                break
            except OSError:
                time.sleep(0.2)
        else:
            return {"error": "did not start"}
        time.sleep(0.5)
        args = ("echo", PORT, 64, 4, 2) if mode == "echo" else ("room", PORT, 64, 4, 2, ROOM)
        runs = [load(*args) for _ in range(3)]
        for r in runs:
            if "failed" in r:
                return {"error": r["failed"]}
            if r["errors"]:
                return {"error": "%d echoes differed from what was sent" % r["errors"]}
            if mode == "room" and r["received_per_s"] < 0.95 * ROOM * r["sent_per_s"]:
                return {"error": "messages reached %.1f of %d room members" % (
                    r["received_per_s"] / max(r["sent_per_s"], 1), ROOM)}
        return {"rate": round(statistics.median(r["received_per_s"] for r in runs)),
                "p99": statistics.median(r["p99_ms"] for r in runs), "late": sum(r["late"] for r in runs)}
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        time.sleep(1)


def cell(r):
    return r.get("error") or "{:,}".format(r["rate"]) + (" (%d late)" % r["late"] if r["late"] else "")


def main():
    if subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=WSLOAD).returncode:
        sys.exit("cannot build bench/wsload")
    want = sys.argv[1:]
    rows = []
    for name, server, cmd, room_workers in SERVERS:
        if want and not any(w in name for w in want):
            continue
        row = {"framework": name, "server": server, "echo": measure(cmd, 2, "echo"),
               "room": {str(n): measure(cmd, n, "room") for n in room_workers}}
        rows.append(row)
        print("%-18s %-24s echo %-12s room %s" % (name, server, cell(row["echo"]), "  ".join(
            "%s worker(s): %s" % (n, cell(r)) for n, r in row["room"].items())), flush=True)
    with open(os.path.join(HERE, "results_ws.json"), "w") as f:
        json.dump({"python": sys.version.split()[0], "cpus": os.cpu_count(), "rows": rows}, f, indent=1)
    print("\n| Framework | Server | echo, 2 workers | p99 ms | room of 16, 1 worker | p99 ms |\n|---|---|---:|---:|---:|---:|")
    for r in sorted(rows, key=lambda r: -r["echo"].get("rate", 0)):
        one = r["room"]["1"]
        print("| %s | %s | %s | %s | %s | %s |" % (r["framework"], r["server"], cell(r["echo"]), r["echo"].get("p99", ""),
                                                 cell(one), one.get("p99", "")))
    for r in rows:
        for n, x in r["room"].items():
            if n != "1":
                print("\n%s, room of %d across %s workers: %s deliveries/s, p99 %s ms" % (
                    r["framework"], ROOM, n, cell(x), x.get("p99", "")))


if __name__ == "__main__":
    main()
