"""Tabs of the interface: users can add, rename, move, and delete them.

Deleting a tab deletes what it holds: the devices and P&ID of a control tab, the steps of a
checklist tab. The last tab cannot be deleted.
"""

import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from khaleesi.auth import CurrentUser
from khaleesi.device_store import TabName, TabType


class TabCreate(BaseModel):
    name: TabName
    type: TabType


class TabUpdate(BaseModel):
    name: TabName | None = None
    position: int | None = Field(default=None, ge=0)


router = APIRouter(prefix="/api/tabs")


@router.get("")
def list_tabs(_: CurrentUser, request: Request) -> list[dict]:
    """Tabs in display order."""
    return request.app.state.devices.list_tabs()


@router.post("", status_code=201)
async def add_tab(payload: TabCreate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    tab = await run_in_threadpool(
        state.devices.add_tab, uuid.uuid4().hex, payload.name, payload.type
    )
    await state.hub.broadcast({"type": "tab_added", "tab": tab})
    return tab


@router.delete("/{tab_id}", status_code=204)
async def delete_tab(tab_id: str, _: CurrentUser, request: Request) -> None:
    state = request.app.state
    tab = await run_in_threadpool(state.devices.delete_tab, tab_id)
    if tab is None:
        raise HTTPException(status_code=404, detail="This tab no longer exists")
    if tab.type == "control":
        await run_in_threadpool(state.settings.pid_path_for(tab_id).unlink, missing_ok=True)
    await state.hub.broadcast({"type": "tab_removed", "id": tab_id})


@router.patch("/{tab_id}")
async def update_tab(tab_id: str, payload: TabUpdate, _: CurrentUser, request: Request) -> dict:
    state = request.app.state
    result = await run_in_threadpool(
        state.devices.update_tab, tab_id, payload.name, payload.position
    )
    if result is None:
        raise HTTPException(status_code=404, detail="This tab no longer exists")
    tab, order = result
    await state.hub.broadcast({"type": "tab_updated", "tab": tab, "order": order})
    return tab
