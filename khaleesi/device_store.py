"""JSON storage of the test stand: tabs, sensors, actuators, sensor types and checklist steps."""

import threading
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from khaleesi.files import write_atomically

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
# Positions are fractions of the P&ID size, so they hold at any screen size.
Coordinate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
ActuatorKind = Literal["valve", "cylinder"]
SensorKind = Literal["analog", "digital"]
TabType = Literal["control", "data", "visualization", "checklist"]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, max_length=16)]
Decimals = Annotated[int, Field(ge=0, le=6)]
Channel = Annotated[int, Field(ge=0, le=63)]
Limit = Annotated[float, Field(allow_inf_nan=False)]


class Actuator(BaseModel):
    id: str
    name: Name
    kind: ActuatorKind
    state: str
    x: Coordinate
    y: Coordinate
    tab_id: str | None = None
    pin: Channel | None = None
    default_state: str | None = None
    updated_by: str | None = None
    updated_at: str | None = None


class Sensor(BaseModel):
    id: str
    name: Name
    kind: SensorKind
    x: Coordinate
    y: Coordinate
    tab_id: str | None = None
    type: str | None = None
    channel: Channel | None = None
    formula: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    unit: Unit = ""
    decimals: Decimals = 2
    min: Limit | None = None
    max: Limit | None = None


class Tab(BaseModel):
    id: str
    name: Name
    type: TabType


class SensorType(BaseModel):
    id: str
    label: Name
    signal: SensorKind
    unit: Unit = ""
    decimals: Decimals = 2


class Step(BaseModel):
    id: str
    tab_id: str
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    checked_by: str | None = None
    checked_at: str | None = None


class _DeviceFile(BaseModel):
    actuators: list[Actuator] = []
    sensors: list[Sensor] = []
    tabs: list[Tab] = []
    sensor_types: list[SensorType] = []
    steps: list[Step] = []


class DeviceFileError(Exception):
    """The device file exists but cannot be used."""


def _layout_changes(name: str | None, x: float | None, y: float | None) -> dict:
    changes = {"name": name, "x": x, "y": y}
    return {field: value for field, value in changes.items() if value is not None}


class DeviceStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def initialize(self) -> None:
        """Creates the file if needed, and refuses to replace one it cannot read."""
        if self._path.exists():
            self._read()
        else:
            self._write(_DeviceFile())
        self._seed_first_tab()

    def list_devices(self) -> dict:
        devices = self._read()
        return {
            "actuators": [item.model_dump() for item in devices.actuators],
            "sensors": [item.model_dump() for item in devices.sensors],
        }

    def list_actuators(self) -> list[dict]:
        return self.list_devices()["actuators"]

    def get_actuator(self, actuator_id: str) -> dict | None:
        actuator = self._find(self._read().actuators, actuator_id)
        return actuator.model_dump() if actuator else None

    def add_actuator(
        self, actuator_id: str, name: str, kind: str, state: str, x: float, y: float, **more
    ) -> dict:
        actuator = Actuator(id=actuator_id, name=name, kind=kind, state=state, x=x, y=y, **more)
        return self._add("actuators", actuator)

    def update_actuator(self, actuator_id: str, changes: dict) -> dict | None:
        return self._change("actuators", actuator_id, changes)

    def update_actuator_layout(
        self, actuator_id: str, name: str | None, x: float | None, y: float | None
    ) -> dict | None:
        return self._change("actuators", actuator_id, _layout_changes(name, x, y))

    def set_actuator_state(
        self, actuator_id: str, state: str, updated_by: str, updated_at: str
    ) -> dict | None:
        changes = {"state": state, "updated_by": updated_by, "updated_at": updated_at}
        return self._change("actuators", actuator_id, changes)

    def delete_actuator(self, actuator_id: str) -> bool:
        return self._delete("actuators", actuator_id)

    def add_sensor(self, sensor_id: str, name: str, kind: str, x: float, y: float, **more) -> dict:
        return self._add("sensors", Sensor(id=sensor_id, name=name, kind=kind, x=x, y=y, **more))

    def update_sensor(self, sensor_id: str, changes: dict) -> dict | None:
        return self._change("sensors", sensor_id, changes)

    def update_sensor_layout(
        self, sensor_id: str, name: str | None, x: float | None, y: float | None
    ) -> dict | None:
        return self._change("sensors", sensor_id, _layout_changes(name, x, y))

    def delete_sensor(self, sensor_id: str) -> bool:
        return self._delete("sensors", sensor_id)

    # --- Tabs ---

    @staticmethod
    def _present_tabs(devices: _DeviceFile) -> list[dict]:
        return [{**tab.model_dump(), "position": index} for index, tab in enumerate(devices.tabs)]

    def list_tabs(self) -> list[dict]:
        return self._present_tabs(self._read())

    def get_tab(self, tab_id: str) -> dict | None:
        return next((tab for tab in self.list_tabs() if tab["id"] == tab_id), None)

    def add_tab(self, tab_id: str, name: str, tab_type: str) -> dict:
        with self._lock:
            devices = self._read()
            devices.tabs.append(Tab(id=tab_id, name=name, type=tab_type))
            self._write(devices)
            return self._present_tabs(devices)[-1]

    def update_tab(
        self, tab_id: str, name: str | None, position: int | None
    ) -> tuple[dict, list[str]] | None:
        """Renames and/or moves a tab. Returns the tab and the new order of every tab id."""
        with self._lock:
            devices = self._read()
            tab = next((item for item in devices.tabs if item.id == tab_id), None)
            if tab is None:
                return None
            if name is not None:
                tab.name = name
            if position is not None:
                devices.tabs.remove(tab)
                devices.tabs.insert(max(0, min(position, len(devices.tabs))), tab)
            self._write(devices)
            presented = self._present_tabs(devices)
        return next(item for item in presented if item["id"] == tab_id), [
            t.id for t in devices.tabs
        ]

    def delete_tab(self, tab_id: str) -> bool:
        """Removes a tab with its devices and steps."""
        with self._lock:
            devices = self._read()
            if not any(tab.id == tab_id for tab in devices.tabs):
                return False
            devices.tabs = [tab for tab in devices.tabs if tab.id != tab_id]
            devices.actuators = [item for item in devices.actuators if item.tab_id != tab_id]
            devices.sensors = [item for item in devices.sensors if item.tab_id != tab_id]
            devices.steps = [step for step in devices.steps if step.tab_id != tab_id]
            self._write(devices)
        return True

    def _seed_first_tab(self) -> None:
        """A new installation starts with one control tab, which also adopts older devices."""
        with self._lock:
            devices = self._read()
            if devices.tabs:
                return
            first = Tab(id="control", name="Control", type="control")
            devices.tabs.append(first)
            for device in [*devices.actuators, *devices.sensors]:
                device.tab_id = first.id
            self._write(devices)

    # --- Sensor types ---

    def list_sensor_types(self) -> list[dict]:
        return [item.model_dump() for item in self._read().sensor_types]

    def add_sensor_type(self, type_id: str, label: str, signal: str, unit: str, decimals: int):
        with self._lock:
            devices = self._read()
            sensor_type = SensorType(
                id=type_id, label=label, signal=signal, unit=unit, decimals=decimals
            )
            devices.sensor_types.append(sensor_type)
            self._write(devices)
        return sensor_type.model_dump()

    # --- Checklist steps ---

    def list_steps(self, tab_id: str) -> list[dict]:
        return [step.model_dump() for step in self._read().steps if step.tab_id == tab_id]

    def add_step(self, step_id: str, tab_id: str, text: str) -> dict:
        with self._lock:
            devices = self._read()
            step = Step(id=step_id, tab_id=tab_id, text=text)
            devices.steps.append(step)
            self._write(devices)
        return step.model_dump()

    def update_step(
        self,
        step_id: str,
        text: str | None,
        checked: bool | None,
        position: int | None,
        username: str,
        stamp: str,
    ) -> tuple[dict, list[str]] | None:
        """Edits, ticks or moves a step. Returns it with the order of its checklist."""
        with self._lock:
            devices = self._read()
            step = next((item for item in devices.steps if item.id == step_id), None)
            if step is None:
                return None
            if text is not None:
                step.text = text
            if checked is not None:
                step.checked_by, step.checked_at = (username, stamp) if checked else (None, None)
            if position is not None:
                siblings = [item for item in devices.steps if item.tab_id == step.tab_id]
                siblings.remove(step)
                siblings.insert(max(0, min(position, len(siblings))), step)
                others = [item for item in devices.steps if item.tab_id != step.tab_id]
                devices.steps = others + siblings
            self._write(devices)
            order = [item.id for item in devices.steps if item.tab_id == step.tab_id]
        return step.model_dump(), order

    def delete_step(self, step_id: str) -> str | None:
        """Removes a step and returns the id of its tab, or None when it does not exist."""
        with self._lock:
            devices = self._read()
            step = next((item for item in devices.steps if item.id == step_id), None)
            if step is None:
                return None
            devices.steps.remove(step)
            self._write(devices)
        return step.tab_id

    def reset_steps(self, tab_id: str) -> None:
        with self._lock:
            devices = self._read()
            for step in devices.steps:
                if step.tab_id == tab_id:
                    step.checked_by = step.checked_at = None
            self._write(devices)

    def _read(self) -> _DeviceFile:
        try:
            return _DeviceFile.model_validate_json(self._path.read_bytes())
        except ValidationError as error:
            raise DeviceFileError(f"{self._path} is not a valid device file: {error}") from error

    def _write(self, devices: _DeviceFile) -> None:
        write_atomically(self._path, devices.model_dump_json(indent=2).encode() + b"\n")

    @staticmethod
    def _find(devices: list, device_id: str) -> Actuator | Sensor | None:
        return next((device for device in devices if device.id == device_id), None)

    def _add(self, section: str, device: Actuator | Sensor) -> dict:
        with self._lock:
            devices = self._read()
            getattr(devices, section).append(device)
            self._write(devices)
        return device.model_dump()

    def _change(self, section: str, device_id: str, changes: dict) -> dict | None:
        with self._lock:
            devices = self._read()
            device = self._find(getattr(devices, section), device_id)
            if device is None:
                return None
            for field, value in changes.items():
                setattr(device, field, value)
            self._write(devices)
        return device.model_dump()

    def _delete(self, section: str, device_id: str) -> bool:
        with self._lock:
            devices = self._read()
            items = getattr(devices, section)
            device = self._find(items, device_id)
            if device is None:
                return False
            items.remove(device)
            self._write(devices)
        return True
