"""Checklist steps, ticked before a test and shared live between screens.

The server records who ticked a step and when; the browser never sends these.
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from khaleesi.auth import CurrentUser
from khaleesi.device_store import StepText


class StepCreate(BaseModel):
    text: StepText


class StepUpdate(BaseModel):
    text: StepText | None = None
    position: int | None = Field(default=None, ge=0)
    checked: bool | None = None


_NOT_FOUND = HTTPException(status_code=404, detail="This step no longer exists")

router = APIRouter(prefix="/api")


@router.get("/tabs/{tab_id}/steps")
def list_steps(tab_id: str, _: CurrentUser, request: Request) -> list[dict]:
    request.app.state.devices.require_tab(tab_id, "checklist")
    return request.app.state.devices.list_steps(tab_id)


@router.post("/tabs/{tab_id}/steps", status_code=201)
async def add_step(tab_id: str, payload: StepCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    step = await run_in_threadpool(state.devices.add_step, uuid.uuid4().hex, tab_id, payload.text)
    await state.hub.broadcast({"type": "step_added", "step": step})
    return step


@router.post("/tabs/{tab_id}/steps/reset", status_code=204)
async def reset_steps(tab_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    await run_in_threadpool(state.devices.reset_steps, tab_id)
    await state.hub.broadcast({"type": "steps_reset", "tab_id": tab_id})


@router.patch("/steps/{step_id}")
async def update_step(
    step_id: str, payload: StepUpdate, username: CurrentUser, request: Request
) -> dict:
    state = request.app.state
    result = await run_in_threadpool(
        state.devices.update_step,
        step_id,
        text=payload.text,
        position=payload.position,
        checked=payload.checked,
        username=username,
        timestamp=datetime.now(UTC).isoformat(),
    )
    if result is None:
        raise _NOT_FOUND
    step, order = result
    await state.hub.broadcast({"type": "step_updated", "step": step, "order": order})
    return step


@router.delete("/steps/{step_id}", status_code=204)
async def delete_step(step_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    tab_id = await run_in_threadpool(state.devices.delete_step, step_id)
    if tab_id is None:
        raise _NOT_FOUND
    await state.hub.broadcast({"type": "step_removed", "id": step_id, "tab_id": tab_id})
