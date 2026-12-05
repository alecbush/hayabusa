// React 19 SSR baseline (the renderer under Next.js, without Next's router/middleware overhead).
// Same tree as demo_ui.py /items: layout + nav + table of 20 Row components with Links + embedded JSON.
// WORKERS=2 PORT=8060 node xlang/react_ssr.js     (bench mode: node xlang/react_ssr.js --time)
const cluster = require("cluster"), http = require("http");
const R = process.env.REACT_DIR ? process.env.REACT_DIR.replace(/\/?$/, "/") : "";  // default: ./node_modules (npm i react react-dom)
const React = require(R + "react"), { renderToString } = require(R + "react-dom/server");
const h = React.createElement;
process.env.NODE_ENV = "production";

const ROWS = Array.from({ length: 20 }, (_, i) => ({ id: i + 1, name: "item" + (i + 1), price: i + 1 }));
const Link = ({ href, children }) => h("a", { href, onClick: () => {}, onMouseEnter: () => {} }, children);
const Nav = () => h("nav", null, h(Link, { href: "/" }, "Home"), " | ", h(Link, { href: "/items" }, "Items"),
  " | ", h(Link, { href: "/items-isr" }, "Items (ISR)"));
const Layout = ({ children }) => h("div", { className: "app" }, h(Nav), h("main", null, children));
const Row = ({ r }) => h("tr", null, h("td", null, r.id), h("td", null, h(Link, { href: "/items/" + r.id }, r.name)), h("td", null, r.price));
const Items = ({ data }) => h("div", null, h("h1", null, data.title), h("table", null, h("tbody", null, data.rows.map(r => h(Row, { key: r.id, r })))));
const Counter = ({ start }) => { const [n, setN] = React.useState(start); return h("button", { onClick: () => setN(n + 1) }, "clicked " + n); };
const Home = () => h("div", null, h("h1", null, "fastview"), h("p", null, "Server-rendered, then a single-page app."), h(Counter, { start: 0 }));

const esc = s => JSON.stringify(s).replace(/</g, "\\u003c").replace(/>/g, "\\u003e").replace(/&/g, "\\u0026");
function page(path) {
  let title, body, data;
  if (path === "/items") { data = { title: "Items", rows: ROWS }; title = "Items"; body = renderToString(h(Layout, null, h(Items, { data }))); }
  else if (path === "/") { data = {}; title = "Home"; body = renderToString(h(Layout, null, h(Home))); }
  else return null;
  return `<!doctype html><html><head><meta charset="utf-8"><title>${title}</title></head><body><div id="__next">${body}</div>` +
    `<script id="__NEXT_DATA__" type="application/json">${esc({ path, title, data })}</script></body></html>`;
}

if (process.argv.includes("--time")) {
  for (const p of ["/items", "/"]) {
    for (let i = 0; i < 20000; i++) page(p);  // warm up the JIT
    let best = 1e9;
    for (let k = 0; k < 7; k++) { const t = process.hrtime.bigint(); for (let i = 0; i < 5000; i++) page(p); best = Math.min(best, Number(process.hrtime.bigint() - t) / 5000 / 1000); }
    console.log(p, best.toFixed(1), "us/render");
  }
} else if (cluster.isPrimary) {
  for (let i = 0; i < +(process.env.WORKERS || 2); i++) cluster.fork();
} else {
  http.createServer((req, res) => {
    const out = page(req.url);
    if (out === null) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { "Content-Type": "text/html; charset=UTF-8" }); res.end(out);
  }).listen(+(process.env.PORT || 8060));
}
