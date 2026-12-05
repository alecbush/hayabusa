#!/bin/bash
# chat benchmark: fresh server per run; "lost" counts messages never delivered after a drain period
cd "$(dirname "$0")"
run() {  # workers clients rooms rate
  pkill -f "examples/chat/app.py"; sleep 1
  (WORKERS=$1 PORT=3000 timeout -k 3 150 python3 ../examples/chat/app.py >/dev/null 2>&1 &)
  sleep 2
  printf "w=%s " "$1"
  timeout -k 3 120 python3 ws_bench.py --clients $2 --rooms $3 --rate $4 --seconds 8 --procs 2 || echo "(run failed)"
  pkill -f examples/chat/app.py; pkill -f ws_bench.py
}
echo "## many users, 1 msg/s each"
run 2 1000 50 1
run 2 2000 100 1
run 2 5000 250 0.2
echo "## busy rooms (20 users), rising rate"
for r in 5 10 20 40 80 160; do run 2 200 10 $r; done
echo "## big rooms (100 users)"
run 2 500 5 4
run 2 500 5 8
echo "## 1 worker vs 2"
run 1 200 10 40
run 1 200 10 80
