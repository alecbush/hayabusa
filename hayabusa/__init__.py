"""Hayabusa: a fast, fully synchronous Python web framework with a Hono-style API.

    from hayabusa import Hayabusa

    app = Hayabusa()
    app.get("/", lambda c: c.text("Hello"))

    if __name__ == "__main__":
        app.listen(port=3000)

Batteries live in submodules and load only when imported:
hayabusa.orm (ORM + migrations), hayabusa.pg (Postgres driver), hayabusa.view (SSR + SPA components),
hayabusa.templates (HTML templates), hayabusa.middleware (CORS, sessions, CSRF, security headers).
"""
from .server import (Context, Hayabusa, HTTPException, UploadFile, WebSocket, WSEvent, serve, threaded,
                     upgradeWebSocket)

__version__ = "0.1.0"
__all__ = ["Hayabusa", "Context", "HTTPException", "UploadFile", "WebSocket", "WSEvent", "serve", "threaded",
           "upgradeWebSocket", "__version__"]
