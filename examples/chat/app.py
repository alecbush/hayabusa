"""Chat rooms on WebSockets, with sign-in and per-room access.   python examples/chat/app.py
then open http://127.0.0.1:3000 and sign in as ann / ann-demo-pw (lobby + staff) or bob / bob-demo-pw (lobby).
Messages fan out to everyone in the room across all worker processes.
Production: set CHAT_SECRET (32+ random characters, the same on every server) and CHAT_SECURE_COOKIE=1 behind HTTPS."""
import hashlib
import hmac
import json
import os
import secrets

from hayabusa import Hayabusa, HTTPException, threaded, upgradeWebSocket
from hayabusa import middleware as mw

app = Hayabusa()
# shortcut: a random secret signs everyone out on restart and differs per server; set CHAT_SECRET for real use
app.use(mw.session(os.environ.get("CHAT_SECRET") or secrets.token_hex(32),
                   secure=os.environ.get("CHAT_SECURE_COOKIE") == "1"))
app.use(mw.csrf())  # sign-in and sign-out forms only accept same-site posts


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)


# shortcut: demo accounts hashed at startup; replace with your user store (keep only salt + hash there)
USERS = {}
for _name, _pw in (("ann", "ann-demo-pw"), ("bob", "bob-demo-pw")):
    _salt = os.urandom(16)
    USERS[_name] = (_salt, _hash(_pw, _salt))
_DUMMY = (os.urandom(16), b"")  # unknown names cost the same scrypt as known ones: no user enumeration by timing

# room -> who may join: None = any signed-in user, else a set of user names. Unknown rooms do not exist.
ROOMS = {"lobby": None, "staff": {"ann"}}


def can_join(user, room):
    if room not in ROOMS:
        raise HTTPException(404, "no such room")
    if ROOMS[room] is not None and user not in ROOMS[room]:
        raise HTTPException(403, "not a member of this room")


LOGIN = """<!doctype html><meta charset="utf-8"><title>sign in</title>
<style>body{font:15px system-ui;max-width:20rem;margin:4rem auto}input,button{display:block;width:100%;margin:.4rem 0}</style>
<h1>Sign in</h1><p style="color:#b00">ERROR</p>
<form method="post" action="/login"><input name="user" placeholder="user" autocomplete="username" required autofocus>
<input name="password" type="password" placeholder="password" autocomplete="current-password" required>
<button>Sign in</button></form>"""

PAGE = """<!doctype html><meta charset="utf-8"><title>chat</title>
<style>body{font:15px system-ui;max-width:40rem;margin:2rem auto}#log{height:60vh;overflow:auto;border:1px solid #ccc;padding:.5rem}</style>
<form method="post" action="/logout" style="float:right"><button>Sign out</button></form>
<h1>Room <span id="room"></span></h1><div id="log"></div>
<form id="f"><input id="m" autocomplete="off" maxlength="1000" style="width:80%" autofocus><button>Send</button></form>
<script>
const room = location.hash.slice(1) || "lobby";
document.getElementById("room").textContent = room;
const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/${encodeURIComponent(room)}`);
const log = document.getElementById("log");
const say = (t) => { const p = document.createElement("p"); p.textContent = t; log.append(p); log.scrollTop = log.scrollHeight; };
ws.onmessage = (e) => { const m = JSON.parse(e.data);
  say(m.type === "msg" ? `${m.user}: ${m.text}` : `* ${m.user} ${m.type === "join" ? "joined" : "left"}`); };
ws.onclose = (e) => { if (e.code === 1006) say("* could not join: no access to this room, or signed out"); };
document.getElementById("f").onsubmit = (e) => { e.preventDefault(); const m = document.getElementById("m");
  if (m.value) ws.send(m.value); m.value = ""; };
</script>"""


@app.get("/")
def index(c):
    return c.html(PAGE if c.get("session").get("user") else LOGIN.replace("ERROR", ""))


@app.post("/login")
@threaded  # scrypt takes tens of milliseconds: off the event loop, so other connections keep moving
def login(c):
    form = c.req.parseBody()
    name, password = str(form.get("user", "")), str(form.get("password", ""))
    salt, want = USERS.get(name, _DUMMY)
    ok = hmac.compare_digest(_hash(password, salt), want)  # hashed for unknown names too: same time
    if not want or not ok:
        return c.html(LOGIN.replace("ERROR", "Wrong user or password."), 401)
    c.get("session")["user"] = name
    return c.redirect("/")


@app.post("/logout")
def logout(c):
    c.get("session").clear()
    return c.redirect("/")


@app.get("/ws/:room{[A-Za-z0-9_-]{1,40}}")
@upgradeWebSocket  # also refuses cross-site origins, so another site cannot use the visitor's cookie
def chat(c):
    # checked before the upgrade: a refused client gets an HTTP error and never joins
    name = c.get("session").get("user")
    if not name:
        raise HTTPException(401, "sign in first")
    room = c.req.param("room")
    can_join(name, room)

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
