"""Litestar WebSockets. Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

from litestar import Litestar, WebSocket, websocket
from litestar.exceptions import WebSocketDisconnect

rooms = defaultdict(set)


@websocket("/ws/echo")
async def echo(socket: WebSocket) -> None:
    await socket.accept()
    try:
        while True:
            await socket.send_text(await socket.receive_text())
    except WebSocketDisconnect:
        pass


@websocket("/ws/room/{room:str}")
async def room_(socket: WebSocket, room: str) -> None:
    members = rooms[room]
    await socket.accept()
    members.add(socket)
    try:
        while True:
            text = await socket.receive_text()
            for m in tuple(members):
                await m.send_text(text)
    except WebSocketDisconnect:
        pass
    finally:
        members.discard(socket)


app = Litestar([echo, room_], openapi_config=None)
