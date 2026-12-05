#!/bin/bash
# hayabusa vs Starlette vs Go net/http (Fiber stand-in) vs Node http cluster (Fastify stand-in).
# 2 workers / 2 cores each, keep-alive, 64 connections, best of 3 x 3s. Real Fiber/Fastify apps: xlang/fiber, xlang/fastify.
cd "$(dirname "$0")"
best() { for i in 1 2 3; do "$@"; done | sed 's/,//g' | sort -n -r | head -1; }
stopall() { pkill -f app_hayabusa.py; pkill -f uvicorn; pkill gonethttp; pkill -f node-cluster; pkill -f fiberbench; pkill -f "fastify/server.js"; sleep 2; }
stopall
python3 app_hayabusa.py &
python3 -m uvicorn app_starlette:app --port 8001 --workers 2 --log-level error --no-access-log &
WORKERS=2 node xlang/node-cluster.js &
SERVERS="hayabusa:8010 starlette:8001 node-http:8051"
[ -x xlang/gonethttp/gonethttp ] && { GOMAXPROCS=2 xlang/gonethttp/gonethttp & SERVERS="$SERVERS go-net/http:8050"; }
[ -x xlang/fiber/fiberbench ] && { GOMAXPROCS=2 xlang/fiber/fiberbench & SERVERS="$SERVERS gofiber:8052"; }
[ -d xlang/fastify/node_modules/fastify ] && { WORKERS=2 node xlang/fastify/server.js & SERVERS="$SERVERS fastify:8053"; }
sleep 5
for p in /text /json /html; do
  echo "== $p"; for f in $SERVERS; do printf "%-13s" ${f%:*}; P=$p best python3 load.py ${f#*:} 64 3 1 1; done
done
echo "== template engines inside hayabusa (same page)"
printf "%-13s" "hayabusa"; P=/html best python3 load.py 8010 64 3 1 1
printf "%-13s" "jinja2"; P=/html-jinja best python3 load.py 8010 64 3 1 1
stopall
