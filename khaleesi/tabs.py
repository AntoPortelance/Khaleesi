"""HTTP routes for tabs, the P&ID image of each control tab, and checklist steps."""

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, StringConstraints

from khaleesi.auth import CurrentUser
from khaleesi.bench import detect_image_type
from khaleesi.device_store import Name, TabType
from khaleesi.files import write_atomically

StepText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

_HEADER_BYTES = 12

router = APIRouter(prefix="/api")


class TabCreate(BaseModel):
    name: Name
    type: TabType


class TabUpdate(BaseModel):
    name: Name | None = None
    position: int | None = None


class StepCreate(BaseModel):
    text: StepText


class StepUpdate(BaseModel):
    text: StepText | None = None
    checked: bool | None = None
    position: int | None = None


def _require_tab(request: Request, tab_id: str, tab_type: str | None = None) -> dict:
    tab = request.app.state.devices.get_tab(tab_id)
    if tab is None or (tab_type is not None and tab["type"] != tab_type):
        raise HTTPException(status_code=404, detail="Unknown tab")
    return tab


def _pid_path(request: Request, tab_id: str) -> Path:
    return request.app.state.settings.data_dir / f"pid_{tab_id}"


# ------------------------------------------------------------------ tabs


@router.get("/tabs")
def list_tabs(_: CurrentUser, request: Request) -> list[dict]:
    return request.app.state.devices.list_tabs()


@router.post("/tabs", status_code=201)
async def add_tab(payload: TabCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    tab = await run_in_threadpool(
        state.devices.add_tab, uuid.uuid4().hex, payload.name, payload.type
    )
    await state.hub.broadcast({"type": "tab_added", "tab": tab})
    return tab


@router.patch("/tabs/{tab_id}")
async def update_tab(tab_id: str, payload: TabUpdate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    result = await run_in_threadpool(
        state.devices.update_tab, tab_id, payload.name, payload.position
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown tab")
    tab, order = result
    await state.hub.broadcast({"type": "tab_updated", "tab": tab, "order": order})
    return tab


@router.delete("/tabs/{tab_id}", status_code=204)
async def delete_tab(tab_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    if len(state.devices.list_tabs()) <= 1:
        raise HTTPException(status_code=409, detail="The last tab cannot be deleted")
    if not await run_in_threadpool(state.devices.delete_tab, tab_id):
        raise HTTPException(status_code=404, detail="Unknown tab")
    await run_in_threadpool(_pid_path(request, tab_id).unlink, True)
    await state.hub.broadcast({"type": "tab_removed", "id": tab_id})


# ------------------------------------------------------------------ P&ID image


@router.get("/tabs/{tab_id}/pid")
def get_pid(tab_id: str, _: CurrentUser, request: Request) -> FileResponse:
    _require_tab(request, tab_id, "control")
    path = _pid_path(request, tab_id)
    if not path.exists() and tab_id == "control":  # the image of the single-tab version
        path = request.app.state.settings.pid_path
    try:
        with path.open("rb") as image:
            media_type = detect_image_type(image.read(_HEADER_BYTES))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="No P&ID has been loaded") from None
    return FileResponse(
        path,
        media_type=media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.put("/tabs/{tab_id}/pid", status_code=204)
async def put_pid(tab_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    _require_tab(request, tab_id, "control")
    limit = state.settings.max_pid_bytes
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > limit:
            raise HTTPException(status_code=413, detail="The image must not exceed 10 MB")
    if detect_image_type(bytes(content[:_HEADER_BYTES])) is None:
        raise HTTPException(status_code=415, detail="The image must be PNG, JPEG, or WebP")
    await run_in_threadpool(write_atomically, _pid_path(request, tab_id), bytes(content))
    await state.hub.broadcast({"type": "pid_changed", "tab_id": tab_id})


# ------------------------------------------------------------------ checklist steps


@router.get("/tabs/{tab_id}/steps")
def list_steps(tab_id: str, _: CurrentUser, request: Request) -> list[dict]:
    _require_tab(request, tab_id, "checklist")
    return request.app.state.devices.list_steps(tab_id)


@router.post("/tabs/{tab_id}/steps", status_code=201)
async def add_step(tab_id: str, payload: StepCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    _require_tab(request, tab_id, "checklist")
    step = await run_in_threadpool(state.devices.add_step, uuid.uuid4().hex, tab_id, payload.text)
    await state.hub.broadcast({"type": "step_added", "step": step})
    return step


@router.post("/tabs/{tab_id}/steps/reset", status_code=204)
async def reset_steps(tab_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    _require_tab(request, tab_id, "checklist")
    await run_in_threadpool(state.devices.reset_steps, tab_id)
    await state.hub.broadcast({"type": "steps_reset", "tab_id": tab_id})


@router.patch("/steps/{step_id}")
async def update_step(
    step_id: str, payload: StepUpdate, username: CurrentUser, request: Request
) -> dict:
    state = request.app.state
    stamp = datetime.now(UTC).isoformat()
    result = await run_in_threadpool(
        state.devices.update_step,
        step_id,
        payload.text,
        payload.checked,
        payload.position,
        username,
        stamp,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown step")
    step, order = result
    await state.hub.broadcast({"type": "step_updated", "step": step, "order": order})
    return step


@router.delete("/steps/{step_id}", status_code=204)
async def delete_step(step_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    tab_id = await run_in_threadpool(state.devices.delete_step, step_id)
    if tab_id is None:
        raise HTTPException(status_code=404, detail="Unknown step")
    await state.hub.broadcast({"type": "step_removed", "id": step_id, "tab_id": tab_id})
