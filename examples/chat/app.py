"""Chat rooms on WebSockets.   python examples/chat/app.py   then open http://127.0.0.1:3000
Messages fan out to everyone in the room across all worker processes."""
import json
import os

from hayabusa import Hayabusa, upgradeWebSocket

app = Hayabusa()

PAGE = """<!doctype html><meta charset="utf-8"><title>chat</title>
<style>body{font:15px system-ui;max-width:40rem;margin:2rem auto}#log{height:60vh;overflow:auto;border:1px solid #ccc;padding:.5rem}</style>
<h1>Room <span id="room"></span></h1><div id="log"></div>
<form id="f"><input id="m" autocomplete="off" maxlength="1000" style="width:80%" autofocus><button>Send</button></form>
<script>
const room = location.hash.slice(1) || "lobby", name = prompt("Your name?") || "anon";
document.getElementById("room").textContent = room;
const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/${encodeURIComponent(room)}?name=${encodeURIComponent(name)}`);
const log = document.getElementById("log");
ws.onmessage = (e) => { const m = JSON.parse(e.data), p = document.createElement("p");
  p.textContent = m.type === "msg" ? `${m.user}: ${m.text}` : `* ${m.user} ${m.type === "join" ? "joined" : "left"}`;
  log.append(p); log.scrollTop = log.scrollHeight; };
document.getElementById("f").onsubmit = (e) => { e.preventDefault(); const m = document.getElementById("m");
  if (m.value) ws.send(m.value); m.value = ""; };
</script>"""

app.get("/", lambda c: c.html(PAGE))


@app.get("/ws/:room{[A-Za-z0-9_-]{1,40}}")
@upgradeWebSocket
def chat(c):
    room = c.req.param("room")
    name = (c.req.query("name") or "anon").strip()[:32] or "anon"

    def on_open(evt, ws):
        ws.subscribe(room)
        app.publish(room, json.dumps({"type": "join", "user": name}))

    def on_message(evt, ws):
        if not isinstance(evt.data, str) or not evt.data or len(evt.data) > 1000:
            return  # text only, 1-1000 characters
        app.publish(room, json.dumps({"type": "msg", "user": name, "text": evt.data}))

    def on_close(evt, ws):
        app.publish(room, json.dumps({"type": "leave", "user": name}))

    return {"onOpen": on_open, "onMessage": on_message, "onClose": on_close}


if __name__ == "__main__":
    app.listen(port=int(os.environ.get("PORT", 3000)), host=os.environ.get("HOST", "127.0.0.1"),
               workers=int(os.environ.get("WORKERS", 0)) or None)
