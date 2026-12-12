"""Tabs, sensor types, full sensor settings, checklist steps and the emergency stop."""

from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, add_valve


def first_tab(client: TestClient) -> dict:
    return client.get("/api/tabs").json()[0]


def add_tab(client: TestClient, name: str, tab_type: str) -> dict:
    response = client.post("/api/tabs", json={"name": name, "type": tab_type})
    assert response.status_code == 201
    return response.json()


def test_a_new_installation_starts_with_the_default_tabs(client: TestClient) -> None:
    tabs = client.get("/api/tabs").json()

    assert [(tab["name"], tab["type"], tab["position"]) for tab in tabs] == [
        ("Control", "control", 0),
        ("Live data", "data", 1),
        ("Checklist", "checklist", 2),
    ]


def test_tabs_can_be_added_renamed_moved_and_deleted(client: TestClient) -> None:
    graphs = add_tab(client, "Graphs", "visualization")
    checklist = add_tab(client, "Checks", "checklist")

    renamed = client.patch(f"/api/tabs/{graphs['id']}", json={"name": "Live graphs"}).json()
    assert renamed["name"] == "Live graphs"

    client.patch(f"/api/tabs/{checklist['id']}", json={"position": 0})
    names = [tab["name"] for tab in client.get("/api/tabs").json()]
    assert names == ["Checks", "Control", "Live data", "Checklist", "Live graphs"]

    assert client.delete(f"/api/tabs/{checklist['id']}").status_code == 204
    assert len(client.get("/api/tabs").json()) == 4


def test_the_last_tab_cannot_be_deleted(client: TestClient) -> None:
    for tab in client.get("/api/tabs").json()[1:]:
        assert client.delete(f"/api/tabs/{tab['id']}").status_code == 204
    assert client.delete(f"/api/tabs/{first_tab(client)['id']}").status_code == 409


def test_an_unknown_tab_type_is_refused(client: TestClient) -> None:
    response = client.post("/api/tabs", json={"name": "X", "type": "banana"})
    assert response.status_code == 422


def test_tab_changes_reach_the_screens(client: TestClient) -> None:
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        tab = add_tab(client, "Graphs", "visualization")
        assert screen.receive_json() == {"type": "tab_added", "tab": tab}
        client.delete(f"/api/tabs/{tab['id']}")
        assert screen.receive_json() == {"type": "tab_removed", "id": tab["id"]}


def test_deleting_a_tab_deletes_its_devices(client: TestClient) -> None:
    other = add_tab(client, "Second", "control")
    client.post("/api/sensors", json={"name": "PT-1", "kind": "analog", "tab_id": other["id"]})
    client.delete(f"/api/tabs/{other['id']}")

    assert client.get("/api/devices").json()["sensors"] == []


def test_a_sensor_keeps_all_its_settings(client: TestClient) -> None:
    tab = first_tab(client)
    sensor_type = client.post(
        "/api/sensor-types", json={"label": "Tank pressure", "signal": "analog", "unit": "bar"}
    ).json()

    sensor = client.post(
        "/api/sensors",
        json={
            "name": "PT-101",
            "kind": "analog",
            "tab_id": tab["id"],
            "type": sensor_type["id"],
            "channel": 2,
            "formula": "x * 2",
            "unit": "bar",
            "decimals": 1,
            "min": 2,
            "max": 8,
        },
    ).json()

    assert (sensor["tab_id"], sensor["type"], sensor["channel"]) == (
        tab["id"],
        sensor_type["id"],
        2,
    )
    assert (sensor["unit"], sensor["decimals"], sensor["min"], sensor["max"]) == ("bar", 1, 2, 8)
    assert client.get("/api/devices").json()["sensors"] == [sensor]


def test_a_digital_sensor_has_no_unit_or_range(client: TestClient) -> None:
    response = client.post(
        "/api/sensors", json={"name": "LS-1", "kind": "digital", "unit": "bar", "min": 1}
    )

    assert response.status_code == 422


def test_a_sensor_can_be_reconfigured_and_a_range_can_be_cleared(client: TestClient) -> None:
    sensor = client.post(
        "/api/sensors", json={"name": "PT-1", "kind": "analog", "min": 1, "max": 5}
    ).json()

    changed = client.patch(
        f"/api/sensors/{sensor['id']}", json={"min": None, "unit": "mbar"}
    ).json()

    assert (changed["min"], changed["max"], changed["unit"]) == (None, 5, "mbar")


def test_an_inverted_range_is_refused(client: TestClient) -> None:
    response = client.post(
        "/api/sensors", json={"name": "PT-1", "kind": "analog", "min": 5, "max": 1}
    )
    assert response.status_code == 422


def test_a_sensor_needs_an_existing_type_and_tab(client: TestClient) -> None:
    unknown_type = client.post("/api/sensors", json={"name": "A", "kind": "analog", "type": "nope"})
    unknown_tab = client.post(
        "/api/sensors", json={"name": "A", "kind": "analog", "tab_id": "nope"}
    )

    assert unknown_type.status_code == 422
    assert unknown_tab.status_code == 422


def test_sensor_types_are_listed_and_announced(client: TestClient) -> None:
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        created = client.post(
            "/api/sensor-types", json={"label": "Level", "signal": "digital", "decimals": 0}
        ).json()
        assert screen.receive_json() == {"type": "sensor_type_added", "sensor_type": created}

    assert created["unit"] == "" and created["decimals"] == 0
    assert client.get("/api/sensor-types").json()[-1] == created


def test_actuators_keep_their_tab_pin_and_default_state(client: TestClient) -> None:
    tab = first_tab(client)
    valve = client.post(
        "/api/actuators",
        json={
            "name": "V-1",
            "kind": "valve",
            "tab_id": tab["id"],
            "pin": 17,
            "default_state": "OPEN",
        },
    ).json()

    assert (valve["tab_id"], valve["pin"], valve["default_state"]) == (tab["id"], 17, "OPEN")
    bad = client.post(
        "/api/actuators", json={"name": "V-2", "kind": "valve", "default_state": "EXTENDED"}
    )
    assert bad.status_code == 422


def test_the_emergency_stop_returns_actuators_to_their_default_state(client: TestClient) -> None:
    valve = client.post(
        "/api/actuators", json={"name": "V-1", "kind": "valve", "default_state": "CLOSED"}
    ).json()
    client.post(f"/api/actuators/{valve['id']}/command", json={"target": "OPEN"})

    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        assert client.post("/api/emergency-stop").status_code == 200
        assert screen.receive_json()["actuator"]["state"] == "CLOSED"
        stop = screen.receive_json()

    assert stop["type"] == "emergency_stop" and stop["by"] == "alice"


def test_the_pid_image_belongs_to_a_tab(client: TestClient) -> None:
    tab = first_tab(client)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20

    assert client.get(f"/api/tabs/{tab['id']}/pid").status_code == 404
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        assert client.put(f"/api/tabs/{tab['id']}/pid", content=png).status_code == 204
        assert screen.receive_json() == {"type": "pid_changed", "tab_id": tab["id"]}

    assert client.get(f"/api/tabs/{tab['id']}/pid").content == png
    assert client.put(f"/api/tabs/{tab['id']}/pid", content=b"not an image").status_code == 415


def test_the_pid_only_exists_on_control_tabs(client: TestClient) -> None:
    graphs = add_tab(client, "Graphs", "visualization")
    assert client.get(f"/api/tabs/{graphs['id']}/pid").status_code == 404


def test_a_checklist_can_be_filled_ticked_moved_and_reset(client: TestClient) -> None:
    tab = add_tab(client, "Checks", "checklist")
    steps_url = f"/api/tabs/{tab['id']}/steps"
    first = client.post(steps_url, json={"text": "Open the valve"}).json()
    second = client.post(steps_url, json={"text": "Check the gauge"}).json()

    ticked = client.patch(f"/api/steps/{first['id']}", json={"checked": True}).json()
    assert ticked["checked_by"] == "alice" and ticked["checked_at"]

    client.patch(f"/api/steps/{second['id']}", json={"position": 0})
    assert [step["text"] for step in client.get(steps_url).json()] == [
        "Check the gauge",
        "Open the valve",
    ]

    assert client.post(f"{steps_url}/reset").status_code == 204
    assert all(step["checked_by"] is None for step in client.get(steps_url).json())

    assert client.delete(f"/api/steps/{first['id']}").status_code == 204
    assert [step["id"] for step in client.get(steps_url).json()] == [second["id"]]


def test_steps_belong_to_checklist_tabs(client: TestClient) -> None:
    response = client.post(f"/api/tabs/{first_tab(client)['id']}/steps", json={"text": "x"})
    assert response.status_code == 404


def test_these_routes_need_a_session(anonymous: TestClient) -> None:
    for path in ("/api/tabs", "/api/sensor-types"):
        assert anonymous.get(path).status_code == 401
    assert anonymous.post("/api/emergency-stop").status_code == 401


def test_add_valve_helper_still_works(client: TestClient) -> None:
    assert add_valve(client)["name"] == "V-101"
