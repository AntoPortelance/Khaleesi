"""HTTP routes to list, place, and command actuators."""

import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from khaleesi.auth import CurrentUser
from khaleesi.commands import ALLOWED_STATES, INITIAL_STATES, present
from khaleesi.device_store import ActuatorKind, Channel, Coordinate, Name


class ActuatorCreate(BaseModel):
    name: Name
    kind: ActuatorKind
    tab_id: str | None = None
    pin: Channel | None = None
    default_state: str | None = None
    x: Coordinate = 0.5
    y: Coordinate = 0.5


class LayoutUpdate(BaseModel):
    """Only the fields that are sent change; a null pin unwires the actuator."""

    name: Name | None = None
    x: Coordinate | None = None
    y: Coordinate | None = None
    pin: Channel | None = None
    default_state: str | None = None


def check_default_state(kind: str, default_state: str | None) -> None:
    if default_state is not None and default_state not in ALLOWED_STATES[kind]:
        raise HTTPException(status_code=422, detail="Unknown default state")


class CommandRequest(BaseModel):
    target: str = Field(max_length=32)


router = APIRouter(prefix="/api/actuators")


@router.get("")
def list_actuators(_: CurrentUser, request: Request) -> list[dict]:
    return [present(actuator) for actuator in request.app.state.devices.list_actuators()]


@router.post("", status_code=201)
async def add_actuator(payload: ActuatorCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    check_default_state(payload.kind, payload.default_state)
    if payload.tab_id is not None and state.devices.get_tab(payload.tab_id) is None:
        raise HTTPException(status_code=404, detail="Unknown tab")
    actuator = present(
        await run_in_threadpool(
            state.devices.add_actuator,
            uuid.uuid4().hex,
            payload.name,
            payload.kind,
            INITIAL_STATES[payload.kind],
            payload.x,
            payload.y,
            tab_id=payload.tab_id,
            pin=payload.pin,
            default_state=payload.default_state or INITIAL_STATES[payload.kind],
        )
    )
    await state.hub.broadcast({"type": "actuator_added", "actuator": actuator})
    return actuator


@router.patch("/{actuator_id}")
async def update_actuator(
    actuator_id: str, payload: LayoutUpdate, _: CurrentUser, request: Request
) -> dict:
    state = request.app.state
    changes = payload.model_dump(exclude_unset=True)
    for field in ("name", "x", "y", "default_state"):  # these cannot be cleared
        if field in changes and changes[field] is None:
            del changes[field]
    current = state.devices.get_actuator(actuator_id)
    if current is not None:
        check_default_state(current["kind"], changes.get("default_state"))
    return await state.commands.update_actuator(actuator_id, changes)


@router.delete("/{actuator_id}", status_code=204)
async def delete_actuator(actuator_id: str, _: CurrentUser, request: Request) -> None:
    await request.app.state.commands.remove(actuator_id)


@router.post("/{actuator_id}/command")
async def command_actuator(
    actuator_id: str, payload: CommandRequest, username: CurrentUser, request: Request
) -> dict:
    return await request.app.state.commands.execute(actuator_id, payload.target, username)
