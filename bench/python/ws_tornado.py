"""Tornado WebSockets. Rooms live in this process, so the room test needs one worker."""
from collections import defaultdict

import tornado.httpserver
import tornado.ioloop
import tornado.web
import tornado.websocket

from common import HOST, PORT, WORKERS

rooms = defaultdict(set)


class Echo(tornado.websocket.WebSocketHandler):
    def check_origin(self, origin):
        return True

    def open(self):
        self.set_nodelay(True)  # Tornado leaves Nagle's algorithm on unless asked

    def on_message(self, message):
        self.write_message(message)


class Room(tornado.websocket.WebSocketHandler):
    def check_origin(self, origin):
        return True

    def open(self, room):
        self.set_nodelay(True)
        self.members = rooms[room]
        self.members.add(self)

    def on_message(self, message):
        for m in tuple(self.members):
            m.write_message(message)

    def on_close(self):
        self.members.discard(self)


if __name__ == "__main__":
    server = tornado.httpserver.HTTPServer(tornado.web.Application([("/ws/echo", Echo), (r"/ws/room/(\w+)", Room)]))
    server.bind(PORT, HOST)
    server.start(WORKERS)
    tornado.ioloop.IOLoop.current().start()
