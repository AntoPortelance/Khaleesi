"""HTTP routes for the full device list used at startup, for sensors, and for sensor types."""

import uuid

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from khaleesi.auth import CurrentUser
from khaleesi.commands import present
from khaleesi.device_store import (
    CONTROL_TAB,
    Channel,
    Coordinate,
    Decimals,
    Formula,
    Limit,
    Name,
    SensorKind,
    TabId,
    Unit,
)


class SensorCreate(BaseModel):
    name: Name
    kind: SensorKind
    tab_id: TabId = CONTROL_TAB
    x: Coordinate = 0.5
    y: Coordinate = 0.5
    type: str | None = None
    channel: Channel | None = None
    formula: Formula = ""
    unit: Unit = ""
    decimals: Decimals = 2
    min: Limit | None = None
    max: Limit | None = None


class SensorUpdate(BaseModel):
    """Only the fields sent are changed; null clears type, channel, min, or max."""

    name: Name | None = None
    x: Coordinate | None = None
    y: Coordinate | None = None
    type: str | None = None
    channel: Channel | None = None
    formula: Formula | None = None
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
    fields = {"id": uuid.uuid4().hex, **payload.model_dump()}
    sensor = await run_in_threadpool(state.devices.add_sensor, fields)
    await state.hub.broadcast({"type": "sensor_added", "sensor": sensor})
    return sensor


@router.patch("/sensors/{sensor_id}")
async def update_sensor(
    sensor_id: str, payload: SensorUpdate, _: CurrentUser, request: Request
) -> dict:
    changes = payload.model_dump(exclude_unset=True)
    return await request.app.state.commands.update_sensor(sensor_id, changes)


@router.delete("/sensors/{sensor_id}", status_code=204)
async def delete_sensor(sensor_id: str, _: CurrentUser, request: Request) -> None:
    await request.app.state.commands.remove_sensor(sensor_id)


@router.get("/sensor-types")
def list_sensor_types(_: CurrentUser, request: Request) -> list[dict]:
    """Built-in types first, then the types users added."""
    return request.app.state.devices.list_sensor_types()


@router.post("/sensor-types", status_code=201)
async def add_sensor_type(payload: SensorTypeCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    fields = {"id": uuid.uuid4().hex, **payload.model_dump()}
    sensor_type = await run_in_threadpool(state.devices.add_sensor_type, fields)
    await state.hub.broadcast({"type": "sensor_type_added", "sensor_type": sensor_type})
    return sensor_type
