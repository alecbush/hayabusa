"""aiohttp WebSockets. Served by: gunicorn ws_aiohttp:app -k aiohttp.GunicornUVLoopWebWorker
Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

from aiohttp import WSMsgType, web

rooms = defaultdict(set)


async def echo(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            await ws.send_str(msg.data)
    return ws


async def room(request):
    members = rooms[request.match_info["room"]]
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    members.add(ws)
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                for m in tuple(members):
                    await m.send_str(msg.data)
    finally:
        members.discard(ws)
    return ws


app = web.Application()
app.add_routes([web.get("/ws/echo", echo), web.get("/ws/room/{room}", room)])
