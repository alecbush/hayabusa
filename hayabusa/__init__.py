"""Hayabusa: a fast, fully synchronous Python web framework.

    from hayabusa import Hayabusa

    app = Hayabusa()
    app.get("/", lambda c: c.text("Hello"))

    if __name__ == "__main__":
        app.listen(port=3000)

Batteries live in submodules and load only when imported:
hayabusa.db (databases, models, query builder, migrations), hayabusa.schema (typed input and output validation),
hayabusa.templates (HTML templates), hayabusa.middleware (CORS, sessions, CSRF, security headers).
"""
from .server import (Context, Hayabusa, HTTPException, UploadFile, WebSocket, WSEvent, serve, threaded,
                     upgradeWebSocket)

__version__ = "0.5.0rc1"
__all__ = ["Hayabusa", "Context", "HTTPException", "UploadFile", "WebSocket", "WSEvent", "serve", "threaded",
           "upgradeWebSocket", "__version__"]
