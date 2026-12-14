"""HTTP routes to record tests: start and stop a recording, list them, and read their data.

While a test is open, the acquisition process attaches every stored measurement to it (see
measurements.py). Only one test can be recorded at a time.
"""

import asyncio
import csv
import io
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel

from khaleesi.auth import CurrentUser
from khaleesi.device_store import Name
from khaleesi.measurements import MeasurementStore

router = APIRouter(prefix="/api/tests")

MAX_POINTS = 200_000  # about 28 hours of 1 sensor, or 1 hour of 28 sensors, at 2 per second


class TestStart(BaseModel):
    name: Name


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _store(request: Request) -> MeasurementStore:
    state = request.app.state
    return MeasurementStore(state.db, lambda: state.devices.list_devices()["sensors"])


async def _require_test(request: Request, test_id: int) -> dict:
    test = await asyncio.to_thread(request.app.state.db.get_test, test_id)
    if test is None:
        raise HTTPException(status_code=404, detail="No test has this identifier")
    return test


@router.get("")
async def list_tests(_: CurrentUser, request: Request) -> list[dict]:
    """Every test, the most recent first. The test being recorded has no `ended_at`."""
    return await asyncio.to_thread(request.app.state.db.list_tests)


@router.post("", status_code=201)
async def start_test(payload: TestStart, username: CurrentUser, request: Request) -> dict:
    """Starts recording: measurements are attached to this test until it is stopped."""
    state = request.app.state
    operator_id = await asyncio.to_thread(state.db.find_user_id, username)
    if operator_id is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    test = await asyncio.to_thread(state.db.create_test, payload.name, operator_id, _now())
    await state.hub.broadcast({"type": "test_started", "test": test})
    return test


@router.post("/{test_id}/stop")
async def stop_test(test_id: int, _: CurrentUser, request: Request) -> dict:
    """Stops recording. Stopping a test that is already stopped changes nothing."""
    await _require_test(request, test_id)
    state = request.app.state
    test = await asyncio.to_thread(state.db.end_test, test_id, _now())
    await state.hub.broadcast({"type": "test_stopped", "test": test})
    return test


@router.get("/{test_id}/readings")
async def test_readings(
    test_id: int,
    _: CurrentUser,
    request: Request,
    limit: int = Query(MAX_POINTS, ge=1, le=MAX_POINTS),
) -> dict:
    """The recorded values of a test as [time, value] pairs (epoch seconds), per sensor."""
    test = await _require_test(request, test_id)
    recording = await asyncio.to_thread(_store(request).recording, test_id, limit)
    return {"test": test, **recording}


@router.get("/{test_id}/export.csv")
async def export_test(test_id: int, _: CurrentUser, request: Request) -> Response:
    """The recorded values of a test as a CSV file, one row per measurement."""
    test = await _require_test(request, test_id)
    recording = await asyncio.to_thread(_store(request).recording, test_id, MAX_POINTS)
    rows = sorted(
        (time, series["name"], value, series["unit"])
        for series in recording["series"]
        for time, value in series["points"]
    )
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["time_utc", "epoch_s", "sensor", "value", "unit"])
    for time, name, value, unit in rows:
        stamp = datetime.fromtimestamp(time, UTC).isoformat(timespec="milliseconds")
        writer.writerow([stamp, f"{time:.3f}", name, value, unit])
    filename = f"test-{test['id']}.csv"
    return Response(
        output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
