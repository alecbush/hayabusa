"""Hayabusa WebSockets: /ws/echo, and /ws/room/<name> where a message reaches everyone in the room."""
import logging

from hayabusa import Hayabusa, upgradeWebSocket

from common import HOST, PORT, WORKERS

app = Hayabusa()


@app.get("/ws/echo")
@upgradeWebSocket
def echo(c):
    return {"onMessage": lambda event, ws: ws.send(event.data)}


@app.get("/ws/room/:room")
@upgradeWebSocket
def room(c):
    name = c.req.param("room")
    return {"onOpen": lambda event, ws: ws.subscribe(name),
            "onMessage": lambda event, ws: app.publish(name, event.data)}  # reaches every worker process


if __name__ == "__main__":
    logging.getLogger("hayabusa").setLevel(logging.WARNING)
    app.listen(port=PORT, host=HOST, workers=WORKERS)
