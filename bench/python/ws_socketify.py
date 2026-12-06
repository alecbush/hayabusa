"""socketify WebSockets (uWebSockets, C++). Its publish/subscribe is per process, so the room test
needs one worker."""
import os

from socketify import App, OpCode

from common import PORT, WORKERS


def run():
    app = App()

    def upgrade(res, req, socket_context):  # keep the room name from the URL for the open handler
        res.upgrade(req.get_header("sec-websocket-key"), req.get_header("sec-websocket-protocol"),
                    req.get_header("sec-websocket-extensions"), socket_context, req.get_parameter(0))

    app.ws("/ws/echo", {"message": lambda ws, message, opcode: ws.send(message, opcode)})
    app.ws("/ws/room/:room", {
        "upgrade": upgrade,
        "open": lambda ws: ws.subscribe(ws.get_user_data()),
        "message": lambda ws, message, opcode: app.publish(ws.get_user_data(), message, OpCode.TEXT)})
    app.listen(PORT, lambda config: None)
    app.run()


if __name__ == "__main__":
    for _ in range(WORKERS - 1):
        if os.fork() == 0:
            break
    run()
