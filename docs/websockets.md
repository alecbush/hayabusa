# WebSockets

A WebSocket route is a `GET` route wrapped in `upgradeWebSocket`. The function you write receives the context of the upgrade request and returns the callbacks for that connection.

```python
import json
from hayabusa import Hayabusa, upgradeWebSocket

app = Hayabusa()


@app.get("/ws/:room{[a-z0-9-]{1,40}}")
@upgradeWebSocket
def chat(c):
    room = c.req.param("room")
    name = (c.req.query("name") or "anon")[:32]

    def on_open(event, ws):
        ws.subscribe(room)
        app.publish(room, json.dumps({"type": "join", "user": name}))

    def on_message(event, ws):
        if isinstance(event.data, str) and 0 < len(event.data) <= 1000:
            app.publish(room, json.dumps({"type": "msg", "user": name, "text": event.data}))

    def on_close(event, ws):
        app.publish(room, json.dumps({"type": "leave", "user": name}))

    return {"onOpen": on_open, "onMessage": on_message, "onClose": on_close}
```

This sketch trusts whatever name the client sends and lets anyone join any room. `examples/chat/app.py` is the same app with a page in front of it, plus sign-in (`middleware.session`) and a per-room member list, both checked before the upgrade: raise `HTTPException(401)` or `HTTPException(403)` in the function and the client never connects.

## Callbacks

Every callback is optional and receives `(event, ws)`.

| Callback | When | `event` |
|---|---|---|
| `onOpen` | the connection is established | |
| `onMessage` | a message arrived | `event.data`: `str` for text, `bytes` for binary |
| `onClose` | the connection ended, for any reason | `event.code`, `event.reason` |

## The socket

| Call | Effect |
|---|---|
| `ws.send(data)` | send `str` as text or `bytes` as binary; returns `False` if the socket is no longer open |
| `ws.close(code=1000, reason="")` | start a clean close |
| `ws.subscribe(topic)`, `ws.unsubscribe(topic)` | join or leave a topic |
| `ws.publish(topic, data)` | send to every subscriber of the topic except this socket |
| `ws.data` | a dict that is yours, for per-connection state |
| `ws.readyState` | 1 open, 2 closing, 3 closed |

## Publish and subscribe

`app.publish(topic, data)` sends a message to every socket subscribed to the topic, **on every worker**. Workers relay messages to each other over private channels, so a chat room or a live dashboard works with any number of workers and no external broker.

`app.publish()` can be called from anywhere inside a running server: a WebSocket callback, an HTTP handler, a `@threaded` handler, or your own background thread.

```python
@app.post("/orders")
@threaded
def create_order(c):
    order = Order.create(**order_fields(c))
    app.publish("orders", json.dumps({"id": order.id, "total": str(order.total)}))
    return c.json(order, 201)
```

Workers form a balanced tree with one socket pair per link. With N workers the master holds 2 × (N − 1) relay descriptors, and each worker uses at most three relay sockets. Messages can cross several workers. A slow or restarting intermediate worker may delay delivery to its branch, and full queues can drop messages. Use durable storage for events that clients must be able to replay.

The relay reaches the workers of one server. To fan out across several servers, subscribe each server to a shared broker (Redis, NATS, PostgreSQL `LISTEN`) in a background thread and call `app.publish()` when a message arrives.

## Authentication

The function wrapped by `upgradeWebSocket` runs before the connection is accepted and has the full request: cookies, headers, query string. Raise there to refuse the upgrade.

```python
@app.get("/ws")
@upgradeWebSocket
def feed(c):
    user_id = c.get("session").get("uid")          # the session middleware ran first
    if user_id is None:
        raise HTTPException(401)
    return {"onOpen": lambda event, ws: ws.subscribe("user:%d" % user_id)}
```

### Origins

Browsers do not apply the same-origin policy to WebSockets, so any website could open a socket to yours with the visitor's cookies. By default Hayabusa therefore refuses an upgrade whose `Origin` header names a different host.

```python
upgradeWebSocket(handler, origins=["https://app.example.com"])    # these origins only
upgradeWebSocket(handler, origins="*")                            # anyone: public, cookie-less endpoints only
```

Other options: `protocols=["v1"]` to negotiate a subprotocol, and `max_message=1048576` for the largest message accepted, in bytes.

## Rules for callbacks

Callbacks run on the worker's event loop, like inline handlers. Keep them quick. For slow work, hand off to a thread and reply from there: every method of `ws` (`send`, `close`, `subscribe`, `unsubscribe`, `publish`) and `app.publish()` may be called from any thread. A call from another thread is carried out by the event loop a moment later, in the order the calls were made.

```python
def on_message(event, ws):
    threading.Thread(target=answer, args=(event.data, ws), daemon=True).start()

def answer(question, ws):
    ws.send(slow_lookup(question))
```

An exception in `onOpen` or `onMessage` is logged and closes that connection with code 1011. Other connections are not affected.

## What the server handles for you

- **Dead connections.** The server pings a silent connection every 20 seconds (`ws_ping`) and drops it if nothing comes back.
- **Slow readers.** A client that does not read is dropped once 4 MB is waiting for it (`ws_max_pending`), so one stalled client cannot exhaust memory.
- **Shutdown.** On SIGTERM every socket is sent close code 1001. Clients should reconnect, and reach another server or the restarted one.
- **Protocol errors.** Oversized messages, invalid UTF-8 and malformed frames close the connection with the matching close code.

A browser should reconnect with a delay that grows, since any connection can drop:

```js
function connect(delay = 500) {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/lobby`);
  ws.onmessage = (e) => show(JSON.parse(e.data));
  ws.onopen = () => { delay = 500; };
  ws.onclose = () => setTimeout(() => connect(Math.min(delay * 2, 15000)), delay);
}
connect();
```

Behind nginx, a WebSocket route needs the upgrade headers passed through. See [Deployment](deployment.md#reverse-proxy).
