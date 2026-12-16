"""Hayabusa (pure Python and Rust core) against Go Fiber and Fastify, with the harness of bench/python/run.py.

    (cd bench/xlang/fiber && go build -o fiberbench .) && (cd bench/xlang/fastify && npm ci)
    python bench/xlang/run.py [name-filter ...]      # needs wrk; the Rust core row needs `pip install ./core`

Same pinning, wrk settings, body checks and median of 3 runs as the Python table. Results: bench/xlang/results.json.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "python"))
import run  # noqa: E402

HPY = run.HPY
SERVERS = [
    ("hayabusa", "built in", [HPY, "run_hayabusa.py"], {"HAYABUSA_CORE": "0"}),
    ("hayabusa + Rust core", "built in", [HPY, "run_hayabusa.py"], {}),
    ("go fiber v2", "built in (fasthttp)", [os.path.join(HERE, "fiber", "fiberbench")], {"GOMAXPROCS": "2"}),
    ("fastify 5", "node 22, 2 cluster workers", ["node", os.path.join(HERE, "fastify", "server.js")], {"WORKERS": "2"}),
]

if __name__ == "__main__":
    run.main(SERVERS, out=os.path.join(HERE, "results.json"))
