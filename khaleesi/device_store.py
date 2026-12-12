"""JSON storage of the test stand's configuration: tabs, sensors and actuators with their
positions and wiring, custom sensor types, and checklist steps.

Rules that involve several records (a GPIO pin used twice, a sensor type that does not
exist) are checked here, under the same lock as the write, so two requests cannot both pass.
"""

import threading
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_validator

from khaleesi.files import write_atomically
from khaleesi.formula import is_valid_formula

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
# Positions are fractions of the P&ID size, so they hold at any screen size.
Coordinate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
ActuatorKind = Literal["valve", "cylinder"]
SensorKind = Literal["analog", "digital"]
# BCM numbering of the Raspberry Pi header.
Pin = Annotated[int, Field(ge=0, le=27)]
# An ADC channel (0 to 7) for analog sensors, a BCM GPIO pin for digital ones.
Channel = Annotated[int, Field(ge=0, le=27)]
Formula = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Unit = Annotated[str, StringConstraints(strip_whitespace=True, max_length=12)]
Decimals = Annotated[int, Field(ge=0, le=4)]
Limit = Annotated[float, Field(allow_inf_nan=False)]
StepText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]

TabId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
TabName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]
TabType = Literal["control", "data", "visualization", "checklist"]

# Identifiers of the tabs created with a new file, or added to a file written before tabs
# existed: its devices go on the control tab, and its P&ID stays the control tab's image.
CONTROL_TAB = "control"
CHECKLIST_TAB = "checklist"

ALLOWED_STATES = {
    "valve": ("OPEN", "CLOSED"),
    "cylinder": ("EXTENDED", "RETRACTED"),
}
INITIAL_STATES = {"valve": "CLOSED", "cylinder": "RETRACTED"}
MAX_ADC_CHANNEL = 7


class Tab(BaseModel):
    id: str
    name: TabName
    type: TabType


DEFAULT_TABS = (
    Tab(id=CONTROL_TAB, name="Control", type="control"),
    Tab(id="data", name="Live data", type="data"),
    Tab(id=CHECKLIST_TAB, name="Checklist", type="checklist"),
)


class Actuator(BaseModel):
    id: str
    tab_id: TabId = CONTROL_TAB
    name: Name
    kind: ActuatorKind
    state: str
    default_state: str
    pin: Pin | None = None
    x: Coordinate
    y: Coordinate
    updated_by: str | None = None
    updated_at: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _fill_default_state(cls, data: Any) -> Any:
        # Files written before default states existed start from the initial state.
        if isinstance(data, dict) and "default_state" not in data:
            return {**data, "default_state": INITIAL_STATES.get(data.get("kind"))}
        return data


class Sensor(BaseModel):
    id: str
    tab_id: TabId = CONTROL_TAB
    name: Name
    kind: SensorKind
    type: str | None = None
    channel: Channel | None = None
    formula: Formula = ""
    unit: Unit = ""
    decimals: Decimals = 2
    min: Limit | None = None
    max: Limit | None = None
    x: Coordinate
    y: Coordinate


class SensorType(BaseModel):
    id: str
    label: Name
    signal: SensorKind
    unit: Unit = ""
    decimals: Decimals = 2


class Step(BaseModel):
    id: str
    tab_id: str = CHECKLIST_TAB
    text: StepText
    checked_by: str | None = None
    checked_at: str | None = None


# Suggested units and decimals only: the user can change them on each sensor.
BUILTIN_SENSOR_TYPES = (
    SensorType(id="pressure", label="Pressure", signal="analog", unit="bar", decimals=2),
    SensorType(id="temperature", label="Temperature", signal="analog", unit="°C", decimals=1),
    SensorType(id="thrust", label="Thrust", signal="analog", unit="N", decimals=1),
    SensorType(id="flow", label="Flow", signal="analog", unit="L/min", decimals=2),
    SensorType(id="switch", label="Switch", signal="digital", unit="", decimals=0),
)


class _DeviceFile(BaseModel):
    tabs: list[Tab] = Field(default_factory=lambda: list(DEFAULT_TABS))
    actuators: list[Actuator] = []
    sensors: list[Sensor] = []
    sensor_types: list[SensorType] = []
    steps: list[Step] = []


class DeviceFileError(Exception):
    """The device file exists but cannot be used."""


class TabNotFoundError(Exception):
    """No tab of the expected type has this identifier."""


class LastTabError(Exception):
    """Deleting this tab would leave none."""


class InvalidSettingError(Exception):
    """A value is refused for a reason that a single field cannot express."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(f"{field}: {message}")


class WiringConflictError(InvalidSettingError):
    """The pin, channel, or label is already taken by another record."""


def _gpio(device: Actuator | Sensor) -> int | None:
    if isinstance(device, Actuator):
        return device.pin
    return device.channel if device.kind == "digital" else None


def _adc(device: Actuator | Sensor) -> int | None:
    if isinstance(device, Sensor) and device.kind == "analog":
        return device.channel
    return None


def _present_tabs(tabs: list[Tab]) -> list[dict]:
    return [{**tab.model_dump(), "position": index} for index, tab in enumerate(tabs)]


def _require_tab(devices: "_DeviceFile", tab_id: str, tab_type: str) -> Tab:
    tab = next((tab for tab in devices.tabs if tab.id == tab_id), None)
    if tab is None or tab.type != tab_type:
        raise TabNotFoundError(tab_id)
    return tab


def _present_steps(steps: list[Step], tab_id: str) -> list[dict]:
    on_tab = [step for step in steps if step.tab_id == tab_id]
    return [{**step.model_dump(), "position": index} for index, step in enumerate(on_tab)]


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

    # ------------------------------------------------------------------ tabs

    def list_tabs(self) -> list[dict]:
        return _present_tabs(self._read().tabs)

    def require_tab(self, tab_id: str, tab_type: str) -> None:
        """Raises TabNotFoundError unless a tab of this type has this identifier."""
        _require_tab(self._read(), tab_id, tab_type)

    def add_tab(self, tab_id: str, name: str, tab_type: str) -> dict:
        """Adds a tab at the end of the row."""
        tab = Tab(id=tab_id, name=name, type=tab_type)
        with self._lock:
            devices = self._read()
            devices.tabs.append(tab)
            self._write(devices)
            return _present_tabs(devices.tabs)[-1]

    def update_tab(
        self, tab_id: str, name: str | None, position: int | None
    ) -> tuple[dict, list[str]] | None:
        """Renames and/or moves a tab; returns it with the new order of every tab id."""
        with self._lock:
            devices = self._read()
            tab = self._find(devices.tabs, tab_id)
            if tab is None:
                return None
            if name is not None:
                tab.name = name
            if position is not None:
                devices.tabs.remove(tab)
                devices.tabs.insert(min(position, len(devices.tabs)), tab)
            self._write(devices)
            presented = _present_tabs(devices.tabs)
        order = [item["id"] for item in presented]
        return next(item for item in presented if item["id"] == tab_id), order

    def delete_tab(self, tab_id: str) -> Tab | None:
        """Removes a tab with its devices and steps; returns it, or None if unknown."""
        with self._lock:
            devices = self._read()
            tab = self._find(devices.tabs, tab_id)
            if tab is None:
                return None
            if len(devices.tabs) == 1:
                raise LastTabError(tab_id)
            devices.tabs.remove(tab)
            devices.actuators = [item for item in devices.actuators if item.tab_id != tab_id]
            devices.sensors = [item for item in devices.sensors if item.tab_id != tab_id]
            devices.steps = [item for item in devices.steps if item.tab_id != tab_id]
            self._write(devices)
        return tab

    # ------------------------------------------------------------------ devices

    def list_devices(self) -> dict:
        return self._read().model_dump(include={"actuators", "sensors"})

    def list_actuators(self) -> list[dict]:
        return self.list_devices()["actuators"]

    def get_actuator(self, actuator_id: str) -> dict | None:
        actuator = self._find(self._read().actuators, actuator_id)
        return actuator.model_dump() if actuator else None

    def add_actuator(self, fields: dict) -> dict:
        """``fields`` holds everything but the state, which starts at the default state."""
        default_state = fields.get("default_state") or INITIAL_STATES[fields["kind"]]
        actuator = Actuator.model_validate(
            {**fields, "default_state": default_state, "state": default_state}
        )
        return self._add("actuators", actuator)

    def update_actuator(self, actuator_id: str, changes: dict) -> dict | None:
        return self._change("actuators", actuator_id, changes)

    def set_actuator_state(
        self, actuator_id: str, state: str, updated_by: str, updated_at: str
    ) -> dict | None:
        changes = {"state": state, "updated_by": updated_by, "updated_at": updated_at}
        return self._change("actuators", actuator_id, changes)

    def reset_actuators(self, updated_by: str, updated_at: str) -> list[dict]:
        """Returns every actuator to its default state; returns those that changed."""
        with self._lock:
            devices = self._read()
            changed = []
            for actuator in devices.actuators:
                if actuator.state != actuator.default_state:
                    actuator.state = actuator.default_state
                    actuator.updated_by = updated_by
                    actuator.updated_at = updated_at
                    changed.append(actuator.model_dump())
            if changed:
                self._write(devices)
        return changed

    def delete_actuator(self, actuator_id: str) -> bool:
        return self._delete("actuators", actuator_id)

    def add_sensor(self, fields: dict) -> dict:
        return self._add("sensors", Sensor.model_validate(fields))

    def update_sensor(self, sensor_id: str, changes: dict) -> dict | None:
        return self._change("sensors", sensor_id, changes)

    def delete_sensor(self, sensor_id: str) -> bool:
        return self._delete("sensors", sensor_id)

    # ------------------------------------------------------------------ sensor types

    def list_sensor_types(self) -> list[dict]:
        custom = self._read().sensor_types
        return [sensor_type.model_dump() for sensor_type in (*BUILTIN_SENSOR_TYPES, *custom)]

    def add_sensor_type(self, fields: dict) -> dict:
        sensor_type = SensorType.model_validate(fields)
        if sensor_type.signal == "digital" and sensor_type.unit:
            raise InvalidSettingError("unit", "A digital signal has no unit.")
        with self._lock:
            devices = self._read()
            taken = {known.label.casefold() for known in self._all_types(devices)}
            if sensor_type.label.casefold() in taken:
                raise WiringConflictError("label", f"A type named {sensor_type.label} exists.")
            devices.sensor_types.append(sensor_type)
            self._write(devices)
        return sensor_type.model_dump()

    # ------------------------------------------------------------------ checklist steps

    def list_steps(self, tab_id: str) -> list[dict]:
        return _present_steps(self._read().steps, tab_id)

    def add_step(self, step_id: str, tab_id: str, text: str) -> dict:
        step = Step(id=step_id, tab_id=tab_id, text=text)
        with self._lock:
            devices = self._read()
            _require_tab(devices, tab_id, "checklist")
            devices.steps.append(step)
            self._write(devices)
            return _present_steps(devices.steps, tab_id)[-1]

    def update_step(
        self,
        step_id: str,
        *,
        text: str | None,
        position: int | None,
        checked: bool | None,
        username: str,
        timestamp: str,
    ) -> tuple[dict, list[str]] | None:
        """Changes a step; returns it with the new order of its tab, or None if unknown."""
        with self._lock:
            devices = self._read()
            step = self._find(devices.steps, step_id)
            if step is None:
                return None
            if text is not None and text != step.text:
                # A ticked step whose wording changed has not been checked as written.
                step.text = text
                step.checked_by = step.checked_at = None
            if checked is True:
                step.checked_by, step.checked_at = username, timestamp
            elif checked is False:
                step.checked_by = step.checked_at = None
            if position is not None:
                devices.steps = self._move(devices.steps, step, position)
            self._write(devices)
            presented = _present_steps(devices.steps, step.tab_id)
        order = [item["id"] for item in presented]
        return next(item for item in presented if item["id"] == step_id), order

    def delete_step(self, step_id: str) -> str | None:
        """Removes a step and returns its tab, or None if it does not exist."""
        with self._lock:
            devices = self._read()
            step = self._find(devices.steps, step_id)
            if step is None:
                return None
            devices.steps.remove(step)
            self._write(devices)
        return step.tab_id

    def reset_steps(self, tab_id: str) -> None:
        with self._lock:
            devices = self._read()
            _require_tab(devices, tab_id, "checklist")
            for step in devices.steps:
                if step.tab_id == tab_id:
                    step.checked_by = step.checked_at = None
            self._write(devices)

    # ------------------------------------------------------------------ internals

    def _read(self) -> _DeviceFile:
        try:
            return _DeviceFile.model_validate_json(self._path.read_bytes())
        except ValidationError as error:
            raise DeviceFileError(f"{self._path} is not a valid device file: {error}") from error

    def _write(self, devices: _DeviceFile) -> None:
        write_atomically(self._path, devices.model_dump_json(indent=2).encode() + b"\n")

    @staticmethod
    def _find(items: list, item_id: str) -> Any:
        return next((item for item in items if item.id == item_id), None)

    @staticmethod
    def _move(steps: list[Step], step: Step, position: int) -> list[Step]:
        on_tab = [item for item in steps if item.tab_id == step.tab_id and item is not step]
        on_tab.insert(min(position, len(on_tab)), step)
        return [item for item in steps if item.tab_id != step.tab_id] + on_tab

    @staticmethod
    def _all_types(devices: _DeviceFile) -> list[SensorType]:
        return [*BUILTIN_SENSOR_TYPES, *devices.sensor_types]

    def _check(self, devices: _DeviceFile, device: Actuator | Sensor) -> None:
        """Checks the rules that span several fields or several records."""
        if not any(tab.id == device.tab_id and tab.type == "control" for tab in devices.tabs):
            raise InvalidSettingError("tab_id", "Devices can only be placed on a control tab.")
        if isinstance(device, Actuator):
            if device.default_state not in ALLOWED_STATES[device.kind]:
                raise InvalidSettingError(
                    "default_state", f"This state is not valid for a {device.kind}."
                )
            field = "pin"
        else:
            self._check_sensor(devices, device)
            field = "channel"

        others = [item for item in (*devices.actuators, *devices.sensors) if item.id != device.id]
        for number_of, label in ((_gpio, "GPIO"), (_adc, "ADC channel")):
            number = number_of(device)
            if number is None:
                continue
            owner = next((other for other in others if number_of(other) == number), None)
            if owner is not None:
                raise WiringConflictError(
                    field, f"{label} {number} is already used by {owner.name}."
                )

    def _check_sensor(self, devices: _DeviceFile, sensor: Sensor) -> None:
        if sensor.type is not None:
            sensor_type = self._find(self._all_types(devices), sensor.type)
            if sensor_type is None:
                raise InvalidSettingError("type", "This sensor type does not exist.")
            if sensor_type.signal != sensor.kind:
                raise InvalidSettingError("type", f"This type is for {sensor_type.signal} sensors.")
        if sensor.kind == "analog":
            if sensor.channel is not None and sensor.channel > MAX_ADC_CHANNEL:
                raise InvalidSettingError("channel", "An ADC channel goes from 0 to 7.")
            if sensor.formula and not is_valid_formula(sensor.formula):
                raise InvalidSettingError(
                    "formula", "Use only x, numbers, + - * / and parentheses."
                )
            if sensor.min is not None and sensor.max is not None and sensor.min >= sensor.max:
                raise InvalidSettingError("max", "The maximum must be greater than the minimum.")
        elif sensor.formula or sensor.unit or sensor.min is not None or sensor.max is not None:
            raise InvalidSettingError(
                "kind", "A digital sensor has no formula, unit, minimum, or maximum."
            )

    def _add(self, section: str, device: Actuator | Sensor) -> dict:
        with self._lock:
            devices = self._read()
            self._check(devices, device)
            getattr(devices, section).append(device)
            self._write(devices)
        return device.model_dump()

    def _change(self, section: str, device_id: str, changes: dict) -> dict | None:
        with self._lock:
            devices = self._read()
            items = getattr(devices, section)
            device = self._find(items, device_id)
            if device is None:
                return None
            # The whole record is validated again, so a change cannot break another field.
            updated = type(device).model_validate({**device.model_dump(), **changes})
            self._check(devices, updated)
            items[items.index(device)] = updated
            self._write(devices)
        return updated.model_dump()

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
