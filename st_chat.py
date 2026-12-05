"""Starlette version of chat.py for comparison (not run here: uvicorn needs `pip install websockets` for WebSockets).
    uvicorn st_chat:app --port 3001 --workers 1 --log-level warning
    python3 ws_bench.py --port 3001 --clients 200 --rooms 10 --rate 20
Broadcast is in-process only, so this must run with ONE worker: Starlette has no cross-worker fan-out without
an external broker (Redis, NATS ...). fastframe2 relays between its workers itself."""
import json
from collections import defaultdict
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

rooms = defaultdict(set)


async def publish(room, text):
    for ws in list(rooms[room]):
        try:
            await ws.send_text(text)
        except Exception:
            rooms[room].discard(ws)


async def chat(ws: WebSocket):
    room = ws.path_params["room"]
    name = (ws.query_params.get("name") or "anon").strip()[:32] or "anon"
    await ws.accept()
    rooms[room].add(ws)
    await publish(room, json.dumps({"type": "join", "user": name}))
    try:
        while True:
            text = await ws.receive_text()
            if 0 < len(text) <= 1000:
                await publish(room, json.dumps({"type": "msg", "user": name, "text": text}))
    except WebSocketDisconnect:
        rooms[room].discard(ws)
        await publish(room, json.dumps({"type": "leave", "user": name}))


app = Starlette(routes=[WebSocketRoute("/ws/{room}", chat)])
