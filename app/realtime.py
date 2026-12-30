"""
Real-time updates over WebSockets.

Every connected app joins one or more channels:
  user:<id>   a customer's or driver's own updates (ride status, offers)
  staff       admins and traffic control (every ride and every car)
  ride:<id>   the car's live position, for the customer of that ride

The API's normal (synchronous) endpoints run in worker threads, so they
publish with publish_from_thread(); the hub hands the message over to the
event loop that owns the WebSocket connections.

This hub lives in one server process. With several server processes you
would put Redis pub/sub behind the same publish() call.
"""

import asyncio
import json
import logging
from collections import defaultdict

from fastapi import WebSocket

log = logging.getLogger("taxiflow.realtime")


class Hub:
    def __init__(self) -> None:
        self.channels: dict[str, set[WebSocket]] = defaultdict(set)
        self.loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def join(self, ws: WebSocket, channel: str) -> None:
        self.channels[channel].add(ws)

    def leave(self, ws: WebSocket, channel: str | None = None) -> None:
        names = [channel] if channel else list(self.channels)
        for name in names:
            self.channels[name].discard(ws)
            if not self.channels[name]:
                self.channels.pop(name, None)

    def connections(self) -> int:
        return len({ws for sockets in self.channels.values() for ws in sockets})

    async def publish(self, channel: str, message: dict) -> None:
        text = json.dumps(message, default=str)
        for ws in list(self.channels.get(channel, ())):
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001 – a closed connection must not stop the others
                self.leave(ws)

    def publish_from_thread(self, channel: str, message: dict) -> None:
        """Safe to call from a normal (non-async) endpoint."""
        if self.loop is None or self.loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.loop.create_task(self.publish(channel, message))
        else:
            asyncio.run_coroutine_threadsafe(self.publish(channel, message), self.loop)


hub = Hub()
