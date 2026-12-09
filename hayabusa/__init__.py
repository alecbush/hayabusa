"""Hayabusa: a fast, fully synchronous Python web framework.

    from hayabusa import Hayabusa

    app = Hayabusa()
    app.get("/", lambda c: c.text("Hello"))

    if __name__ == "__main__":
        app.listen(port=3000)

Batteries live in submodules and load only when imported:
hayabusa.db (database connection and raw SQL), hayabusa.migrations (migration files and runner),
hayabusa.orm (models, built on both), hayabusa.schema (typed input and output validation),
hayabusa.templates (HTML templates), hayabusa.middleware (CORS, sessions, CSRF, security headers).
"""
from .server import (Context, Hayabusa, HTTPException, UploadFile, WebSocket, WSEvent, serve, threaded,
                     upgradeWebSocket)

__version__ = "0.1.0"
__all__ = ["Hayabusa", "Context", "HTTPException", "UploadFile", "WebSocket", "WSEvent", "serve", "threaded",
           "upgradeWebSocket", "__version__"]
