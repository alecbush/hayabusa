// Node built-in http + cluster stand-in (Fastify unavailable offline). Run: WORKERS=2 node node-cluster.js
const cluster = require("node:cluster");
const http = require("node:http");
const rows = Array.from({ length: 20 }, (_, i) => ({ id: i + 1, name: "item" + (i + 1), price: i + 1 }));
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const page = (title, rows) => `<!doctype html><html><head><title>${esc(title)}</title></head><body><h1>${esc(title)}</h1><table>${rows.map((r) => `<tr><td>${esc(r.id)}</td><td>${esc(r.name)}</td><td>${esc(r.price)}</td></tr>`).join("")}</table></body></html>`;
if (cluster.isPrimary) {
  for (let i = 0; i < Number(process.env.WORKERS || 2); i++) cluster.fork();
} else {
  http.createServer((req, res) => {
    if (req.url === "/text") { res.writeHead(200, { "Content-Type": "text/plain; charset=UTF-8" }); res.end("Hello, World!"); }
    else if (req.url === "/json") { res.writeHead(200, { "Content-Type": "application/json" }); res.end(JSON.stringify({ message: "Hello, World!" })); }
    else if (req.url === "/html") { res.writeHead(200, { "Content-Type": "text/html; charset=UTF-8" }); res.end(page("Items", rows)); }
    else { res.writeHead(404); res.end("Not Found"); }
  }).listen(8051);
}
