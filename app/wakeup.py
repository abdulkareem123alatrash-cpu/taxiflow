"""
A doorbell for the background job.

The dispatcher runs every couple of seconds anyway, but when something
happens that can change who should drive what (a new booking, a car becomes
free, an offer is declined) we ring the bell so it runs at once. Bookings
then get a car in well under a second instead of waiting for the next round.
"""

import asyncio


class Wakeup:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event: asyncio.Event | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._event = asyncio.Event()

    def ring(self) -> None:
        """Safe to call from any thread, and harmless when nothing is listening."""
        if self._loop is not None and self._event is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._event.set)

    async def wait(self, timeout: float) -> None:
        if self._event is None:
            await asyncio.sleep(timeout)
            return
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        self._event.clear()


dispatch_bell = Wakeup()
