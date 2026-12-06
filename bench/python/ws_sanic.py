"""Sanic WebSockets. Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

from sanic import Sanic

from common import HOST, PORT, WORKERS

app = Sanic("bench_ws")
rooms = defaultdict(set)


@app.websocket("/ws/echo")
async def echo(request, ws):
    async for text in ws:
        await ws.send(text)


@app.websocket("/ws/room/<room>")
async def room_(request, ws, room):
    members = rooms[room]
    members.add(ws)
    try:
        async for text in ws:
            for m in tuple(members):
                await m.send(text)
    finally:
        members.discard(ws)


if __name__ == "__main__":
    app.run(host=HOST, port=PORT, workers=WORKERS, access_log=False, debug=False)
