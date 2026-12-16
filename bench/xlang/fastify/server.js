// Fastify app for bench/xlang/run.py: same three routes as bench/python/common.py, 2 cluster workers.
// /html uses an escaping template literal (no template engine), so it is a lower bound on Fastify's template cost.
const cluster = require("node:cluster");
const fastify = require("fastify");
const rows = Array.from({ length: 20 }, (_, i) => ({ id: i + 1, name: "item" + (i + 1), price: i + 1 }));
const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => map[c]);
const page = (title, rows) =>
  `<!doctype html><html><head><title>${esc(title)}</title></head><body><h1>${esc(title)}</h1><table>` +
  rows.map((r) => `<tr><td>${esc(r.id)}</td><td>${esc(r.name)}</td><td>${esc(r.price)}</td></tr>`).join("") +
  `</table></body></html>`;

if (cluster.isPrimary) {
  for (let i = 0; i < Number(process.env.WORKERS || 2); i++) cluster.fork();
} else {
  const app = fastify({ logger: false });
  app.get("/text", async (req, reply) => { reply.type("text/plain; charset=utf-8"); return "Hello, World!"; });
  app.get("/json", async () => ({ message: "Hello, World!" }));
  app.get("/html", async (req, reply) => { reply.type("text/html; charset=utf-8"); return page("Items", rows); });
  app.listen({ host: "127.0.0.1", port: Number(process.env.PORT || 8000) }).catch((e) => { console.error(e); process.exit(1); });
}
