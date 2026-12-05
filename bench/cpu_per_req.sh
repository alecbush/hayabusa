#!/bin/bash
# CPU microseconds each server spends per request (server process tree only), independent of load-generator speed.
cd "$(dirname "$0")"
tree_cpu() {  # total utime+stime (clock ticks) of a pid and all descendants
  local pids="$1" all="" next
  while [ -n "$pids" ]; do all="$all $pids"; next=""; for p in $pids; do next="$next $(cat /proc/$p/task/*/children 2>/dev/null)"; done; pids=$(echo $next); done
  for p in $all; do awk '{print $14+$15}' /proc/$p/stat 2>/dev/null; done | awk '{s+=$1} END {print s+0}'
}
measure() {  # name pid port path
  local before after rps
  before=$(tree_cpu $2)
  rps=$(P=$4 python3 load.py $3 64 4 1 1 | sed 's/[^0-9]//g')
  after=$(tree_cpu $2)
  printf "%-12s %-6s %8s req/s  %6.1f us CPU/request\n" $1 $4 $rps $(echo "($after-$before)*1000000/$(getconf CLK_TCK)/($rps*4)" | bc -l)
}
pkill -f app_hayabusa.py; pkill -f uvicorn; pkill gonethttp; pkill -f node-cluster; sleep 1
python3 app_hayabusa.py & A=$!
python3 -m uvicorn app_starlette:app --port 8001 --workers 2 --log-level error --no-access-log & B=$!
GOMAXPROCS=2 xlang/gonethttp/gonethttp & C=$!
WORKERS=2 node xlang/node-cluster.js & D=$!
sleep 5
for p in /text /json /html; do
  measure hayabusa $A 8010 $p; measure starlette $B 8001 $p; measure go-net/http $C 8050 $p; measure node-http $D 8051 $p
done
measure hb-jinja2 $A 8010 /html-jinja
kill $A $B $C $D; pkill -f uvicorn; pkill -f node-cluster
