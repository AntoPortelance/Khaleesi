import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from khaleesi.app import create_app
from khaleesi.config import Settings
from khaleesi.formula import is_valid_formula
from tests.conftest import ORIGIN, add_valve


def add_sensor(client: TestClient, **fields) -> dict:
    response = client.post("/api/sensors", json={"name": "PT-1", "kind": "analog", **fields})
    assert response.status_code == 201, response.json()
    return response.json()


# ------------------------------------------------------------------ actuators


def test_actuator_starts_in_its_default_state(client: TestClient) -> None:
    valve = client.post(
        "/api/actuators", json={"name": "V-1", "kind": "valve", "default_state": "OPEN", "pin": 17}
    ).json()
    assert (valve["state"], valve["default_state"], valve["pin"]) == ("OPEN", "OPEN", 17)
    assert valve["tab_id"] == "control"


def test_default_state_must_suit_the_kind(client: TestClient) -> None:
    response = client.post(
        "/api/actuators", json={"name": "V-1", "kind": "valve", "default_state": "EXTENDED"}
    )
    assert response.status_code == 422
    assert response.json()["detail"].startswith("default_state:")


@pytest.mark.parametrize("pin", [-1, 28, 2.5, "four"])
def test_pin_outside_the_header_is_refused(client: TestClient, pin: object) -> None:
    response = client.post("/api/actuators", json={"name": "V-1", "kind": "valve", "pin": pin})
    assert response.status_code == 422


def test_pin_cannot_be_used_twice(client: TestClient) -> None:
    client.post("/api/actuators", json={"name": "V-1", "kind": "valve", "pin": 4})
    response = client.post("/api/actuators", json={"name": "C-1", "kind": "cylinder", "pin": 4})
    assert response.status_code == 409
    assert response.json()["detail"] == "pin: GPIO 4 is already used by V-1."

    digital = client.post("/api/sensors", json={"name": "SW", "kind": "digital", "channel": 4})
    assert digital.status_code == 409
    assert digital.json()["detail"].startswith("channel: GPIO 4")


def test_settings_change_only_the_fields_sent(client: TestClient, app: FastAPI) -> None:
    valve = client.post("/api/actuators", json={"name": "V-1", "kind": "valve", "pin": 5}).json()

    response = client.patch(f"/api/actuators/{valve['id']}", json={"default_state": "OPEN"})
    assert response.status_code == 200
    stored = app.state.devices.get_actuator(valve["id"])
    assert (stored["pin"], stored["default_state"], stored["state"]) == (5, "OPEN", "CLOSED")

    client.patch(f"/api/actuators/{valve['id']}", json={"pin": None})
    assert app.state.devices.get_actuator(valve["id"])["pin"] is None


def test_keeping_its_own_pin_is_not_a_conflict(client: TestClient) -> None:
    valve = client.post("/api/actuators", json={"name": "V-1", "kind": "valve", "pin": 5}).json()
    response = client.patch(f"/api/actuators/{valve['id']}", json={"name": "V-2", "pin": 5})
    assert response.status_code == 200


def test_required_fields_cannot_be_cleared(client: TestClient) -> None:
    valve = add_valve(client)
    for field in ("name", "x", "default_state"):
        response = client.patch(f"/api/actuators/{valve['id']}", json={field: None})
        assert response.status_code == 422, field


def test_old_device_files_get_default_states(settings: Settings) -> None:
    old = {"actuators": [{"id": "a", "name": "V", "kind": "cylinder", "state": "EXTENDED",
                          "x": 0.1, "y": 0.1}], "sensors": []}  # fmt: skip
    settings.devices_path.write_text(json.dumps(old))

    actuator = create_app(settings).state.devices.get_actuator("a")

    assert (actuator["default_state"], actuator["state"]) == ("RETRACTED", "RETRACTED")


# ------------------------------------------------------------------ emergency stop


def test_emergency_stop_returns_actuators_to_their_default_state(
    client: TestClient, app: FastAPI
) -> None:
    valve = add_valve(client)
    vent = client.post(
        "/api/actuators", json={"name": "V-2", "kind": "valve", "default_state": "OPEN"}
    ).json()
    client.post(f"/api/actuators/{valve['id']}/command", json={"target": "OPEN"})
    client.post(f"/api/actuators/{vent['id']}/command", json={"target": "CLOSED"})

    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        response = client.post("/api/emergency-stop")
        assert response.status_code == 200
        events = [screen.receive_json() for _ in range(3)]

    assert app.state.devices.get_actuator(valve["id"])["state"] == "CLOSED"
    assert app.state.devices.get_actuator(vent["id"])["state"] == "OPEN"
    assert [event["type"] for event in events] == [
        "actuator_updated",
        "actuator_updated",
        "emergency_stop",
    ]
    assert events[-1]["by"] == "alice"


def test_emergency_stop_is_not_refused_during_a_command(client: TestClient, app: FastAPI) -> None:
    valve = add_valve(client)
    client.post(f"/api/actuators/{valve['id']}/command", json={"target": "OPEN"})
    app.state.commands._busy.add(valve["id"])

    assert client.post("/api/emergency-stop").status_code == 200
    assert app.state.devices.get_actuator(valve["id"])["state"] == "CLOSED"


# ------------------------------------------------------------------ sensors


def test_sensor_settings_are_stored(client: TestClient) -> None:
    sensor = add_sensor(
        client, type="pressure", channel=3, formula="x * 2.5 - 1", unit="bar",
        decimals=1, min=0, max=60,
    )  # fmt: skip
    assert (sensor["type"], sensor["channel"], sensor["formula"]) == ("pressure", 3, "x * 2.5 - 1")
    assert (sensor["unit"], sensor["decimals"], sensor["min"], sensor["max"]) == ("bar", 1, 0, 60)


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"channel": 8}, "channel"),
        ({"min": 5, "max": 5}, "max"),
        ({"formula": "__import__('os')"}, "formula"),
        ({"type": "switch"}, "type"),
        ({"type": "unknown"}, "type"),
    ],
)
def test_invalid_analog_settings_name_their_field(
    client: TestClient, fields: dict, field: str
) -> None:
    response = client.post("/api/sensors", json={"name": "PT", "kind": "analog", **fields})
    assert response.status_code == 422
    assert response.json()["detail"].startswith(f"{field}:")


@pytest.mark.parametrize(
    "fields", [{"unit": "bar"}, {"formula": "x"}, {"min": 0}, {"decimals": 5}, {"unit": "x" * 13}]
)
def test_digital_sensors_refuse_analog_settings(client: TestClient, fields: dict) -> None:
    response = client.post("/api/sensors", json={"name": "SW", "kind": "digital", **fields})
    assert response.status_code == 422


def test_analog_channels_and_gpio_pins_are_separate(client: TestClient) -> None:
    add_sensor(client, channel=3)
    assert (
        client.post("/api/actuators", json={"name": "V", "kind": "valve", "pin": 3}).status_code
        == 201
    )
    duplicate = client.post("/api/sensors", json={"name": "PT-2", "kind": "analog", "channel": 3})
    assert duplicate.status_code == 409


def test_sensor_change_is_checked_against_the_whole_record(client: TestClient) -> None:
    sensor = add_sensor(client, min=0, max=10)
    response = client.patch(f"/api/sensors/{sensor['id']}", json={"min": 20})
    assert response.status_code == 422
    assert response.json()["detail"].startswith("max:")

    cleared = client.patch(f"/api/sensors/{sensor['id']}", json={"max": None, "min": 20})
    assert cleared.status_code == 200
    assert (cleared.json()["min"], cleared.json()["max"]) == (20, None)


@pytest.mark.parametrize(
    ("formula", "valid"),
    [
        ("x", True),
        ("(x - 0.5) * 100 / 4", True),
        ("-x + 1e3", True),
        ("x ** 2", False),
        ("y * 2", False),
        ("abs(x)", False),
        ("x.real", False),
        ("'x'", False),
        ("True", False),
        ("x +", False),
        ("(" * 300, False),
    ],
)
def test_formulas_only_use_x_numbers_and_arithmetic(formula: str, valid: bool) -> None:
    assert is_valid_formula(formula) is valid


# ------------------------------------------------------------------ sensor types


def test_builtin_types_are_listed_first(client: TestClient) -> None:
    ids = [sensor_type["id"] for sensor_type in client.get("/api/sensor-types").json()]
    assert ids == ["pressure", "temperature", "thrust", "flow", "switch"]


def test_custom_types_are_added_and_announced(client: TestClient) -> None:
    payload = {"label": "Strain", "signal": "analog", "unit": "µε", "decimals": 0}
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        created = client.post("/api/sensor-types", json=payload)
        assert created.status_code == 201
        event = screen.receive_json()

    assert event == {"type": "sensor_type_added", "sensor_type": created.json()}
    assert created.json() in client.get("/api/sensor-types").json()
    assert add_sensor(client, type=created.json()["id"])["type"] == created.json()["id"]


@pytest.mark.parametrize(
    ("payload", "status_code"),
    [
        ({"label": "pressure", "signal": "analog"}, 409),
        ({"label": "Limit", "signal": "digital", "unit": "V"}, 422),
        ({"label": "", "signal": "analog"}, 422),
        ({"label": "Strain", "signal": "pneumatic"}, 422),
    ],
)
def test_invalid_types_are_refused(client: TestClient, payload: dict, status_code: int) -> None:
    assert client.post("/api/sensor-types", json=payload).status_code == status_code
