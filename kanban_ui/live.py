"""Live-update hub: pushes "something changed" messages to connected pages.

Messages carry no data, only what changed; the page reloads through REST.
``publish`` never raises and never blocks: it may be called from the event
loop or from any worker thread. This module imports nothing from kanban_ui.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any
from urllib.parse import urlsplit

from fastapi import WebSocket

log = logging.getLogger("kanban.live")

SEND_TIMEOUT = 2.0
QUEUE_MAX = 200

_loop: asyncio.AbstractEventLoop | None = None
_clients: dict[WebSocket, asyncio.Queue] = {}


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    """Remember the server's loop so worker threads can publish."""
    global _loop
    _loop = loop


def client_count() -> int:
    return len(_clients)


def _fanout(message: dict[str, Any]) -> None:
    for ws, q in list(_clients.items()):
        try:
            q.put_nowait(message)
        except asyncio.QueueFull:  # a stalled client: drop it
            _drop(ws)


def _drop(ws: WebSocket) -> None:
    _clients.pop(ws, None)
    try:
        asyncio.get_running_loop().create_task(_close(ws))
    except RuntimeError:
        pass


async def _close(ws: WebSocket) -> None:
    try:
        await asyncio.wait_for(ws.close(), SEND_TIMEOUT)
    except Exception:  # noqa: BLE001
        pass


def publish(message: dict[str, Any]) -> None:
    """Queue ``message`` for every connected client. Never raises, never blocks."""
    try:
        loop = _loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _fanout(message)
        else:
            loop.call_soon_threadsafe(_fanout, message)
    except Exception:  # noqa: BLE001
        log.debug("live publish failed", exc_info=True)


async def _writer(ws: WebSocket, q: asyncio.Queue) -> None:
    try:
        while True:
            msg = await q.get()
            await asyncio.wait_for(ws.send_json(msg), SEND_TIMEOUT)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — failed or stalled send: drop the client
        _drop(ws)


def _origin_allowed(ws: WebSocket) -> bool:
    """No Origin (non-browser client), same host as the request, or a configured CORS origin."""
    origin = ws.headers.get("origin")
    if not origin:
        return True
    host = (ws.headers.get("host") or "").lower()
    if host and urlsplit(origin).netloc.lower() == host:
        return True
    allowed = [o.strip().rstrip("/") for o in os.environ.get("KANBAN_CORS_ORIGINS", "").split(",")]
    return origin.rstrip("/") in [o for o in allowed if o]


async def register(ws: WebSocket) -> None:
    """Accept ``ws``, greet it, and hold it until it closes."""
    if not _origin_allowed(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
    try:
        await asyncio.wait_for(ws.send_json({"type": "hello"}), SEND_TIMEOUT)
    except Exception:  # noqa: BLE001
        return
    _clients[ws] = q
    writer = asyncio.get_running_loop().create_task(_writer(ws, q))
    try:
        while True:
            msg = await ws.receive()  # inbound messages are ignored
            if msg.get("type") == "websocket.disconnect":
                break
    except Exception:  # noqa: BLE001
        pass
    finally:
        _clients.pop(ws, None)
        writer.cancel()
