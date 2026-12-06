"""Django Channels: consumers, and groups on the in-memory channel layer (one process only; several
workers need the Redis layer). Served by uvicorn."""
import django
from django.conf import settings

settings.configure(DEBUG=False, SECRET_KEY="bench", ALLOWED_HOSTS=["*"], LOGGING_CONFIG=None,
                   CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
django.setup()

from channels.generic.websocket import AsyncWebsocketConsumer  # noqa: E402
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from django.urls import path  # noqa: E402


class Echo(AsyncWebsocketConsumer):
    async def receive(self, text_data=None, bytes_data=None):
        await self.send(text_data=text_data)


class Room(AsyncWebsocketConsumer):
    async def connect(self):
        self.room = "room_" + self.scope["url_route"]["kwargs"]["room"]
        await self.channel_layer.group_add(self.room, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        await self.channel_layer.group_discard(self.room, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        await self.channel_layer.group_send(self.room, {"type": "chat.message", "text": text_data})

    async def chat_message(self, event):
        await self.send(text_data=event["text"])


app = ProtocolTypeRouter({"websocket": URLRouter([
    path("ws/echo", Echo.as_asgi()), path("ws/room/<str:room>", Room.as_asgi())])})
