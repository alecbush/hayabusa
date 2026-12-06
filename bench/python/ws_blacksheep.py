"""BlackSheep WebSockets. Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

from blacksheep import Application, WebSocket, WebSocketDisconnectError, ws

app = Application()
rooms = defaultdict(set)


@ws("/ws/echo")
async def echo(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            await websocket.send_text(await websocket.receive_text())
    except WebSocketDisconnectError:
        pass


@ws("/ws/room/{room}")
async def room_(websocket: WebSocket, room: str):
    members = rooms[room]
    await websocket.accept()
    members.add(websocket)
    try:
        while True:
            text = await websocket.receive_text()
            for m in tuple(members):
                await m.send_text(text)
    except WebSocketDisconnectError:
        pass
    finally:
        members.discard(websocket)
