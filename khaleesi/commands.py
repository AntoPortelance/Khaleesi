"""Device changes: one operation at a time per device, then a broadcast to all screens.

A command is considered applied as soon as it is valid and written to the device file. The
stored state is the commanded state: no hardware is driven and no feedback is measured yet.
The emergency stop returns every actuator to its default state. It is a software action
only and never replaces the physical emergency stop of the test stand.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi.concurrency import run_in_threadpool

from khaleesi.device_store import ALLOWED_STATES, INITIAL_STATES, DeviceStore
from khaleesi.events import EventHub

__all__ = ["ALLOWED_STATES", "INITIAL_STATES", "CommandService", "present"]


class ActuatorNotFoundError(Exception):
    """No actuator has this identifier."""


class SensorNotFoundError(Exception):
    """No sensor has this identifier."""


class DeviceBusyError(Exception):
    """Another operation is in progress on this device."""


class InvalidTargetError(Exception):
    """The requested state does not exist for this kind of actuator."""


def present(actuator: dict) -> dict:
    """Adds what a client needs to offer only valid commands."""
    return {**actuator, "allowed_states": list(ALLOWED_STATES[actuator["kind"]])}


class CommandService:
    def __init__(self, devices: DeviceStore, hub: EventHub) -> None:
        self._devices = devices
        self._hub = hub
        self._busy: set[str] = set()

    @asynccontextmanager
    async def _exclusive(self, device_id: str) -> AsyncIterator[None]:
        # Checking and adding happen without an await in between, so the event loop
        # makes this atomic. It relies on the server running as a single process.
        if device_id in self._busy:
            raise DeviceBusyError(device_id)
        self._busy.add(device_id)
        try:
            yield
        finally:
            self._busy.discard(device_id)

    async def execute(self, actuator_id: str, target: str, username: str) -> dict:
        async with self._exclusive(actuator_id):
            actuator = await run_in_threadpool(self._devices.get_actuator, actuator_id)
            if actuator is None:
                raise ActuatorNotFoundError(actuator_id)
            if target not in ALLOWED_STATES[actuator["kind"]]:
                raise InvalidTargetError(target)

            timestamp = datetime.now(UTC).isoformat()
            updated = await run_in_threadpool(
                self._devices.set_actuator_state, actuator_id, target, username, timestamp
            )
            if updated is None:
                # Its tab was deleted while the command was being checked.
                raise ActuatorNotFoundError(actuator_id)
            return await self._publish_actuator(updated)

    async def emergency_stop(self, username: str) -> dict:
        # Deliberately ignores the per-actuator exclusion: a stop is never refused because a
        # command is in progress. The store's lock still keeps the file consistent.
        timestamp = datetime.now(UTC).isoformat()
        changed = await run_in_threadpool(self._devices.reset_actuators, username, timestamp)
        for actuator in changed:
            await self._publish_actuator(actuator)
        event = {"type": "emergency_stop", "by": username, "at": timestamp}
        await self._hub.broadcast(event)
        return {**event, "changed": [actuator["id"] for actuator in changed]}

    async def update_actuator(self, actuator_id: str, changes: dict) -> dict:
        async with self._exclusive(actuator_id):
            updated = await run_in_threadpool(self._devices.update_actuator, actuator_id, changes)
            if updated is None:
                raise ActuatorNotFoundError(actuator_id)
            return await self._publish_actuator(updated)

    async def remove(self, actuator_id: str) -> None:
        async with self._exclusive(actuator_id):
            if not await run_in_threadpool(self._devices.delete_actuator, actuator_id):
                raise ActuatorNotFoundError(actuator_id)
            await self._hub.broadcast({"type": "actuator_removed", "id": actuator_id})

    async def update_sensor(self, sensor_id: str, changes: dict) -> dict:
        async with self._exclusive(sensor_id):
            updated = await run_in_threadpool(self._devices.update_sensor, sensor_id, changes)
            if updated is None:
                raise SensorNotFoundError(sensor_id)
            await self._hub.broadcast({"type": "sensor_updated", "sensor": updated})
            return updated

    async def remove_sensor(self, sensor_id: str) -> None:
        async with self._exclusive(sensor_id):
            if not await run_in_threadpool(self._devices.delete_sensor, sensor_id):
                raise SensorNotFoundError(sensor_id)
            await self._hub.broadcast({"type": "sensor_removed", "id": sensor_id})

    async def _publish_actuator(self, actuator: dict) -> dict:
        presented = present(actuator)
        await self._hub.broadcast({"type": "actuator_updated", "actuator": presented})
        return presented
