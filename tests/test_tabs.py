import json

import pytest
from fastapi.testclient import TestClient

from khaleesi.app import create_app
from khaleesi.config import Settings
from tests.conftest import ORIGIN, add_valve

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def add_tab(client: TestClient, name: str, tab_type: str) -> dict:
    response = client.post("/api/tabs", json={"name": name, "type": tab_type})
    assert response.status_code == 201, response.json()
    return response.json()


def test_a_new_file_starts_with_three_tabs(client: TestClient) -> None:
    tabs = client.get("/api/tabs").json()
    assert [(tab["id"], tab["type"], tab["position"]) for tab in tabs] == [
        ("control", "control", 0),
        ("data", "data", 1),
        ("checklist", "checklist", 2),
    ]


def test_a_file_written_before_tabs_keeps_its_devices(settings: Settings) -> None:
    old = {"actuators": [], "sensors": [{"id": "s", "name": "PS11", "kind": "analog",
                                         "x": 0.3, "y": 0.7}]}  # fmt: skip
    settings.devices_path.write_text(json.dumps(old))

    store = create_app(settings).state.devices

    assert [tab["id"] for tab in store.list_tabs()] == ["control", "data", "checklist"]
    assert store.list_devices()["sensors"][0]["tab_id"] == "control"


def test_tabs_are_added_at_the_end_and_announced(client: TestClient) -> None:
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        tab = add_tab(client, "Feed system", "control")
        assert screen.receive_json() == {"type": "tab_added", "tab": tab}

    assert (tab["name"], tab["type"], tab["position"]) == ("Feed system", "control", 3)
    assert client.get("/api/tabs").json()[-1] == tab


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "", "type": "control"},
        {"name": "x" * 33, "type": "data"},
        {"name": "A", "type": "map"},
    ],
)
def test_invalid_tabs_are_refused(client: TestClient, payload: dict) -> None:
    assert client.post("/api/tabs", json=payload).status_code == 422
    assert len(client.get("/api/tabs").json()) == 3


def test_devices_and_pid_go_on_any_control_tab(client: TestClient) -> None:
    tab = add_tab(client, "Feed system", "control")
    payload = {"name": "V-2", "kind": "valve", "tab_id": tab["id"]}
    assert client.post("/api/actuators", json=payload).json()["tab_id"] == tab["id"]

    assert client.put(f"/api/tabs/{tab['id']}/pid", content=PNG).status_code == 204
    assert client.get(f"/api/tabs/{tab['id']}/pid").content == PNG
    assert client.get("/api/tabs/control/pid").status_code == 404


@pytest.mark.parametrize("tab_id", ["checklist", "data", "unknown"])
def test_devices_only_go_on_a_control_tab(client: TestClient, tab_id: str) -> None:
    response = client.post("/api/actuators", json={"name": "V", "kind": "valve", "tab_id": tab_id})
    assert response.status_code == 422
    assert response.json()["detail"].startswith("tab_id:")
    response = client.post("/api/sensors", json={"name": "PT", "kind": "analog", "tab_id": tab_id})
    assert response.status_code == 422


def test_deleting_a_control_tab_deletes_its_devices_and_pid(
    client: TestClient, settings: Settings
) -> None:
    tab = add_tab(client, "Feed system", "control")
    client.post("/api/actuators", json={"name": "V-2", "kind": "valve", "tab_id": tab["id"]})
    client.put(f"/api/tabs/{tab['id']}/pid", content=PNG)
    kept = add_valve(client)

    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        assert client.delete(f"/api/tabs/{tab['id']}").status_code == 204
        assert screen.receive_json() == {"type": "tab_removed", "id": tab["id"]}

    assert [item["id"] for item in client.get("/api/actuators").json()] == [kept["id"]]
    assert not settings.pid_path_for(tab["id"]).exists()
    assert tab["id"] not in [item["id"] for item in client.get("/api/tabs").json()]
    assert client.delete(f"/api/tabs/{tab['id']}").status_code == 404


def test_deleting_a_checklist_tab_deletes_its_steps(client: TestClient, settings: Settings) -> None:
    tab = add_tab(client, "Before firing", "checklist")
    client.post(f"/api/tabs/{tab['id']}/steps", json={"text": "Area clear"})
    client.post("/api/tabs/checklist/steps", json={"text": "Cameras recording"})

    client.delete(f"/api/tabs/{tab['id']}")

    steps = json.loads(settings.devices_path.read_text())["steps"]
    assert [step["text"] for step in steps] == ["Cameras recording"]
    assert client.get(f"/api/tabs/{tab['id']}/steps").status_code == 404


def test_the_last_tab_cannot_be_deleted(client: TestClient) -> None:
    for tab_id in ("data", "checklist"):
        assert client.delete(f"/api/tabs/{tab_id}").status_code == 204
    response = client.delete("/api/tabs/control")
    assert response.status_code == 409
    assert [tab["id"] for tab in client.get("/api/tabs").json()] == ["control"]


def test_tabs_can_be_renamed_and_moved(client: TestClient) -> None:
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        response = client.patch("/api/tabs/control", json={"name": "Feed", "position": 1})
        assert response.status_code == 200
        event = screen.receive_json()

    assert event == {
        "type": "tab_updated",
        "tab": response.json(),
        "order": ["data", "control", "checklist"],
    }
    assert [(tab["id"], tab["name"]) for tab in client.get("/api/tabs").json()][1] == (
        "control",
        "Feed",
    )
    assert client.patch("/api/tabs/control", json={"name": "x" * 33}).status_code == 422
    assert client.patch("/api/tabs/unknown", json={"name": "A"}).status_code == 404
