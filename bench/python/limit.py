"""How close is Hayabusa to the fastest this benchmark can measure?

    python bench/python/limit.py            # needs wrk, a C compiler, and hayabusa-core for the Rust rows

For each route of run.py it measures, with the same CPU pinning and wrk settings as run.py:

  hayabusa       the app of run_hayabusa.py, with the Rust core
  ceiling        ceiling.c serving the very bytes Hayabusa sends, with no HTTP or framework work at all.
                 It is run with 0 to 2 microseconds of busy-waiting per request (a little delay lets the
                 load generator batch its reads), and also with the "same work" delay below; the best of
                 those counts. That is the most requests per
                 second this machine, kernel and load generator can measure for any server.
  same work      ceiling.c busy-waiting, per request, as long as Hayabusa's Python code takes for that request
                 (timed in-process here). No server that runs that Python can be faster than this.

The CPU columns are busy time of the two server CPUs and the two load-generator CPUs during the ceiling run:
when the load generator is at ~100%, the ceiling is the load generator, not the server.
"""
import os
import signal
import subprocess
import sys
import tempfile
import time
import timeit

from run import HERE, PORT, SECONDS, fetch, measure, wrk

ROUTES = ("/text", "/json", "/html")
SPINS = (0, 500, 1000, 2000)


def cpu_times():
    with open("/proc/stat") as f:
        rows = {ln.split()[0]: [int(x) for x in ln.split()[1:9]] for ln in f if ln.startswith("cpu")}
    return {c: (sum(rows["cpu%d" % c]), rows["cpu%d" % c][3] + rows["cpu%d" % c][4]) for c in range(4)}


def busy(before, after):
    """-> busy % of each of CPUs 0-3 between two cpu_times()"""
    return [round(100 * (1 - (after[c][1] - before[c][1]) / max(1, after[c][0] - before[c][0]))) for c in range(4)]


def run_ceiling(binary, spin_ns, response_file, path):
    proc = subprocess.Popen(["taskset", "-c", "0,1", binary, "2", str(PORT), str(spin_ns), response_file],
                            start_new_session=True)
    try:
        for _ in range(50):
            try:
                fetch(path)
                break
            except OSError:
                time.sleep(0.1)
        wrk(path, 1)
        runs = []
        for _ in range(3):
            t0 = cpu_times()
            rps = wrk(path, SECONDS)[0]
            runs.append((rps, busy(t0, cpu_times())))
        return sorted(runs)[1]  # the median run
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        time.sleep(0.5)


def main():
    sys.path.insert(0, HERE)
    import run_hayabusa
    app = run_hayabusa.app
    head = b"GET / HTTP/1.1\r\nHost: 127.0.0.1:%d" % PORT
    python_ns = {p: min(timeit.repeat(lambda: app._fast(b"GET", p.encode(), head, b""), number=20000, repeat=5)) / 20000 * 1e9
                 for p in ROUTES}

    tmp = tempfile.mkdtemp()
    binary = os.path.join(tmp, "ceiling")
    subprocess.run(["cc", "-O2", "-o", binary, os.path.join(HERE, "ceiling.c")], check=True)

    row = measure("hayabusa + Rust core", "built in", [sys.executable, "run_hayabusa.py"], {},
                  {p: lambda body: True for p in ROUTES})
    if row.get("error"):
        sys.exit("hayabusa: " + row["error"])

    print("| Route | hayabusa | ceiling | hayabusa / ceiling | CPU at ceiling: server / wrk | Python per request | same work | 5 x hayabusa |")
    print("|---|---:|---:|---:|---|---:|---:|---:|")
    for p in ROUTES:
        response_file = os.path.join(tmp, p.strip("/"))
        with open(response_file, "wb") as f:
            f.write(app._fast(b"GET", p.encode(), head, b""))
        same = run_ceiling(binary, round(python_ns[p]), response_file, p)
        best = max([run_ceiling(binary, s, response_file, p) for s in SPINS] + [same], key=lambda r: r[0])
        same = same[0]
        h = row[p]
        print("| %s | %s | %s | %d%% | %d%% %d%% / %d%% %d%% | %.1f us | %s | %s |" % (
            p, "{:,}".format(h), "{:,}".format(round(best[0])), 100 * h / best[0], *best[1],
            python_ns[p] / 1000, "{:,}".format(round(same)), "{:,}".format(5 * h)), flush=True)


if __name__ == "__main__":
    main()
