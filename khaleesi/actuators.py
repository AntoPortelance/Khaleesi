"""HTTP routes to list, place, configure, and command actuators, and the emergency stop."""

import uuid

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from khaleesi.auth import CurrentUser
from khaleesi.commands import present
from khaleesi.device_store import CONTROL_TAB, ActuatorKind, Coordinate, Name, Pin, TabId


class ActuatorCreate(BaseModel):
    name: Name
    kind: ActuatorKind
    tab_id: TabId = CONTROL_TAB
    x: Coordinate = 0.5
    y: Coordinate = 0.5
    pin: Pin | None = None
    default_state: str | None = None


class ActuatorUpdate(BaseModel):
    """Only the fields sent are changed; ``"pin": null`` unwires the actuator."""

    name: Name | None = None
    x: Coordinate | None = None
    y: Coordinate | None = None
    pin: Pin | None = None
    default_state: str | None = None


class CommandRequest(BaseModel):
    target: str = Field(max_length=32)


router = APIRouter(prefix="/api/actuators")


@router.get("")
def list_actuators(_: CurrentUser, request: Request) -> list[dict]:
    return [present(actuator) for actuator in request.app.state.devices.list_actuators()]


@router.post("", status_code=201)
async def add_actuator(payload: ActuatorCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    fields = {"id": uuid.uuid4().hex, **payload.model_dump()}
    actuator = present(await run_in_threadpool(state.devices.add_actuator, fields))
    await state.hub.broadcast({"type": "actuator_added", "actuator": actuator})
    return actuator


@router.patch("/{actuator_id}")
async def update_actuator(
    actuator_id: str, payload: ActuatorUpdate, _: CurrentUser, request: Request
) -> dict:
    changes = payload.model_dump(exclude_unset=True)
    return await request.app.state.commands.update_actuator(actuator_id, changes)


@router.delete("/{actuator_id}", status_code=204)
async def delete_actuator(actuator_id: str, _: CurrentUser, request: Request) -> None:
    await request.app.state.commands.remove(actuator_id)


@router.post("/{actuator_id}/command")
async def command_actuator(
    actuator_id: str, payload: CommandRequest, username: CurrentUser, request: Request
) -> dict:
    return await request.app.state.commands.execute(actuator_id, payload.target, username)


safety_router = APIRouter()


@safety_router.post("/api/emergency-stop")
async def emergency_stop(username: CurrentUser, request: Request) -> dict:
    """Software stop only: every actuator returns to its default state."""
    return await request.app.state.commands.emergency_stop(username)
