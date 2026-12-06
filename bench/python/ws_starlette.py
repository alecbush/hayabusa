"""Starlette WebSockets. Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect

rooms = defaultdict(set)


async def echo(ws):
    await ws.accept()
    try:
        while True:
            await ws.send_text(await ws.receive_text())
    except WebSocketDisconnect:
        pass


async def room(ws):
    members = rooms[ws.path_params["room"]]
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


app = Starlette(routes=[WebSocketRoute("/ws/echo", echo), WebSocketRoute("/ws/room/{room}", room)])
