#!/bin/bash
# hayabusa.view SSR vs React 19 renderToString (Node cluster). 2 workers each, 64 conns, best of 3 x 3s.
cd "$(dirname "$0")"
best() { for i in 1 2 3; do "$@"; done | sed 's/,//g' | sort -n -r | head -1; }
stopall() { pkill -f demo_server.py; pkill -f react_ssr.js; sleep 1; }
stopall
WORKERS=2 PORT=3000 python3 ../examples/ssr/demo_server.py >/dev/null 2>&1 &
WORKERS=2 PORT=8060 NODE_ENV=production REACT_DIR=${REACT_DIR:-} node xlang/react_ssr.js >/dev/null 2>&1 &
sleep 3
for f in 3000 8060; do printf "bytes %s /items: " $f; curl -s localhost:$f/items | wc -c; done
for p in /items /; do
  echo "== SSR $p"
  printf "%-22s" "hayabusa.view SSR";        P=$p best python3 load.py 3000 64 3 1 1
  printf "%-22s" "react19 SSR (node)";  P=$p best python3 load.py 8060 64 3 1 1
done
echo "== hayabusa.view extras"
printf "%-22s" "/items-isr (ISR 1s)"; P=/items-isr best python3 load.py 3000 64 3 1 1
printf "%-22s" "/_fv/data (SPA nav)"; P="/_fv/data?p=/items/3" best python3 load.py 3000 64 3 1 1
stopall
