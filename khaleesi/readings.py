"""Live sensor readings pushed to the browsers, and the recent history for new screens."""

import asyncio
import queue
import time

from fastapi import APIRouter, Query, Request

from khaleesi.auth import CurrentUser
from khaleesi.measurements import MeasurementStore

router = APIRouter(prefix="/api")

_POLL_SECONDS = 0.5  # how long the forwarding thread waits before checking again


@router.get("/readings")
async def recent_readings(
    _: CurrentUser, request: Request, window: int = Query(300, ge=1, le=3600)
) -> dict:
    """Returns the last `window` seconds of every sensor as [time, value] pairs.

    A screen that opens in the middle of a test uses it to draw the graphs it missed. Times
    are epoch seconds on the server's clock, sent with `now` so the browser can align them.
    """
    now = time.time()
    state = request.app.state
    store = MeasurementStore(state.db, lambda: state.devices.list_devices()["sensors"])
    readings = await asyncio.to_thread(store.history, now - window)
    return {"now": now, "readings": readings}


def _next_event(telemetry_queue) -> dict | None:
    try:
        return telemetry_queue.get(timeout=_POLL_SECONDS)
    except queue.Empty:
        return None


async def forward_telemetry(telemetry_queue, hub) -> None:
    """Broadcasts every batch from the acquisition process to all connected screens."""
    while True:
        event = await asyncio.to_thread(_next_event, telemetry_queue)
        if event is not None:
            await hub.broadcast(event)
