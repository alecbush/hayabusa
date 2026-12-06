"""FastAPI WebSockets. Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

app = FastAPI()
rooms = defaultdict(set)


@app.websocket("/ws/echo")
async def echo(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_text(await ws.receive_text())
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/room/{room}")
async def room_(ws: WebSocket, room: str):
    members = rooms[room]
    await ws.accept()
    members.add(ws)
    try:
        while True:
            text = await ws.receive_text()
            for m in tuple(members):
                await m.send_text(text)
    except WebSocketDisconnect:
        pass
    finally:
        members.discard(ws)
