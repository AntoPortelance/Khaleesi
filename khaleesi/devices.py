"""HTTP routes for the device list, sensors, sensor types and the emergency stop."""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, StringConstraints

from khaleesi.auth import CurrentUser
from khaleesi.commands import present
from khaleesi.device_store import (
    Channel,
    Coordinate,
    Decimals,
    Limit,
    Name,
    SensorKind,
    Unit,
)


class SensorSettings(BaseModel):
    """What can be set on a sensor. `type` is the id of a sensor type."""

    type: str | None = None
    channel: Channel | None = None
    formula: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    unit: Unit = ""
    decimals: Decimals = 2
    min: Limit | None = None
    max: Limit | None = None


class SensorCreate(SensorSettings):
    name: Name
    kind: SensorKind
    tab_id: str | None = None
    x: Coordinate = 0.5
    y: Coordinate = 0.5


class SensorUpdate(BaseModel):
    """Only the fields that are sent change; a null channel, type, min or max clears it."""

    name: Name | None = None
    x: Coordinate | None = None
    y: Coordinate | None = None
    type: str | None = None
    channel: Channel | None = None
    formula: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    unit: Unit | None = None
    decimals: Decimals | None = None
    min: Limit | None = None
    max: Limit | None = None


class SensorTypeCreate(BaseModel):
    label: Name
    signal: SensorKind
    unit: Unit = ""
    decimals: Decimals = 2


router = APIRouter(prefix="/api")


def _check_type(request: Request, type_id: str | None) -> None:
    known = {item["id"] for item in request.app.state.devices.list_sensor_types()}
    if type_id is not None and type_id not in known:
        raise HTTPException(status_code=422, detail="Unknown sensor type")


def _check_range(low: float | None, high: float | None) -> None:
    if low is not None and high is not None and low >= high:
        raise HTTPException(status_code=422, detail="The maximum must exceed the minimum")


@router.get("/devices")
def list_devices(_: CurrentUser, request: Request) -> dict:
    """Returns every sensor and actuator with its position, to draw the P&ID at startup."""
    devices = request.app.state.devices.list_devices()
    return {
        "actuators": [present(actuator) for actuator in devices["actuators"]],
        "sensors": devices["sensors"],
    }


@router.post("/sensors", status_code=201)
async def add_sensor(payload: SensorCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    _check_type(request, payload.type)
    _check_range(payload.min, payload.max)
    if payload.tab_id is not None and state.devices.get_tab(payload.tab_id) is None:
        raise HTTPException(status_code=404, detail="Unknown tab")
    extra = payload.model_dump(exclude={"name", "kind", "x", "y"})
    if payload.kind == "digital":  # a digital input has no conversion, unit or range
        extra.update(formula="", unit="", decimals=0, min=None, max=None)
    sensor = await run_in_threadpool(
        lambda: state.devices.add_sensor(
            uuid.uuid4().hex, payload.name, payload.kind, payload.x, payload.y, **extra
        )
    )
    await state.hub.broadcast({"type": "sensor_added", "sensor": sensor})
    return sensor


@router.patch("/sensors/{sensor_id}")
async def update_sensor(
    sensor_id: str, payload: SensorUpdate, _: CurrentUser, request: Request
) -> dict:
    state = request.app.state
    changes = payload.model_dump(exclude_unset=True)
    for field in ("name", "x", "y", "formula", "unit", "decimals"):  # cannot be cleared
        if field in changes and changes[field] is None:
            del changes[field]
    _check_type(request, changes.get("type"))
    current = state.devices.list_devices()["sensors"]
    sensor = next((item for item in current if item["id"] == sensor_id), None)
    if sensor is not None:
        _check_range(changes.get("min", sensor["min"]), changes.get("max", sensor["max"]))
    return await state.commands.update_sensor(sensor_id, changes)


@router.delete("/sensors/{sensor_id}", status_code=204)
async def delete_sensor(sensor_id: str, _: CurrentUser, request: Request) -> None:
    await request.app.state.commands.remove_sensor(sensor_id)


@router.get("/sensor-types")
def list_sensor_types(_: CurrentUser, request: Request) -> list[dict]:
    return request.app.state.devices.list_sensor_types()


@router.post("/sensor-types", status_code=201)
async def add_sensor_type(payload: SensorTypeCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    created = await run_in_threadpool(
        state.devices.add_sensor_type,
        uuid.uuid4().hex,
        payload.label,
        payload.signal,
        payload.unit if payload.signal == "analog" else "",
        payload.decimals if payload.signal == "analog" else 0,
    )
    await state.hub.broadcast({"type": "sensor_type_added", "sensor_type": created})
    return created


@router.post("/emergency-stop")
async def emergency_stop(username: CurrentUser, request: Request) -> dict:
    await request.app.state.commands.emergency_stop(username)
    return {"stopped": True}
