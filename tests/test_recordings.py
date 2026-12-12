import csv
import io
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from khaleesi.measurements import MeasurementStore
from tests.conftest import ORIGIN, USERNAME

PRESSURE = {
    "id": "a1",
    "name": "Pressure",
    "kind": "analog",
    "channel": 0,
    "unit": "bar",
    "x": 0.1,
    "y": 0.1,
}


def store_for(app: FastAPI) -> MeasurementStore:
    return MeasurementStore(app.state.db, lambda: app.state.devices.list_devices()["sensors"])


def start(client: TestClient, name: str = "Cold flow 1") -> dict:
    response = client.post("/api/tests", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def test_a_test_is_started_by_the_signed_in_operator(client: TestClient) -> None:
    test = start(client)

    assert test["name"] == "Cold flow 1"
    assert test["operator"] == USERNAME
    assert test["started_at"]
    assert test["ended_at"] is None
    assert client.get("/api/tests").json() == [test]


def test_only_one_test_is_recorded_at_a_time(client: TestClient) -> None:
    start(client)
    response = client.post("/api/tests", json={"name": "Second"})

    assert response.status_code == 409
    assert response.json()["detail"] == "A test is already being recorded"


def test_a_stopped_test_keeps_its_end_and_frees_the_stand(client: TestClient) -> None:
    test = start(client)

    stopped = client.post(f"/api/tests/{test['id']}/stop").json()
    again = client.post(f"/api/tests/{test['id']}/stop").json()

    assert stopped["ended_at"] is not None
    assert again["ended_at"] == stopped["ended_at"]
    start(client, "Cold flow 2")
    assert [t["name"] for t in client.get("/api/tests").json()] == ["Cold flow 2", "Cold flow 1"]


def test_an_unknown_test_is_not_found(client: TestClient) -> None:
    assert client.post("/api/tests/99/stop").status_code == 404
    assert client.get("/api/tests/99/readings").status_code == 404
    assert client.get("/api/tests/99/export.csv").status_code == 404


def test_a_test_needs_a_name(client: TestClient) -> None:
    assert client.post("/api/tests", json={"name": "  "}).status_code == 422


def test_the_routes_need_a_session(anonymous: TestClient) -> None:
    assert anonymous.get("/api/tests").status_code == 401
    assert anonymous.post("/api/tests", json={"name": "x"}).status_code == 401


def test_measurements_are_attached_to_the_open_test_only(client: TestClient, app: FastAPI) -> None:
    app.state.devices.add_sensor(PRESSURE)
    store = store_for(app)
    now = time.time()
    store.store([{"sensor_id": "a1", "time": now - 3, "value": 1.0}])
    test = start(client)
    store.store([{"sensor_id": "a1", "time": now - 2, "value": 2.0}])
    store.store([{"sensor_id": "a1", "time": now - 1, "value": 3.0}])
    client.post(f"/api/tests/{test['id']}/stop")
    store.store([{"sensor_id": "a1", "time": now, "value": 4.0}])

    body = client.get(f"/api/tests/{test['id']}/readings").json()

    assert body["test"]["id"] == test["id"]
    assert body["truncated"] is False
    [series] = body["series"]
    assert series["sensor_id"] == "a1"
    assert series["name"] == "Pressure"
    assert series["unit"] == "bar"
    assert [value for _, value in series["points"]] == [2.0, 3.0]


def test_a_deleted_sensor_keeps_its_recorded_series(client: TestClient, app: FastAPI) -> None:
    app.state.devices.add_sensor(PRESSURE)
    test = start(client)
    store_for(app).store([{"sensor_id": "a1", "time": time.time(), "value": 2.0}])
    app.state.devices.delete_sensor("a1")

    [series] = client.get(f"/api/tests/{test['id']}/readings").json()["series"]

    assert series["sensor_id"] is None
    assert series["name"] == "Pressure"
    assert [value for _, value in series["points"]] == [2.0]


def test_readings_beyond_the_limit_are_reported_as_truncated(
    client: TestClient, app: FastAPI
) -> None:
    app.state.devices.add_sensor(PRESSURE)
    test = start(client)
    now = time.time()
    store_for(app).store(
        [{"sensor_id": "a1", "time": now + i, "value": float(i)} for i in range(5)]
    )

    body = client.get(f"/api/tests/{test['id']}/readings", params={"limit": 3}).json()

    assert body["truncated"] is True
    assert [value for _, value in body["series"][0]["points"]] == [0.0, 1.0, 2.0]


def test_a_test_is_exported_as_csv(client: TestClient, app: FastAPI) -> None:
    app.state.devices.add_sensor(PRESSURE)
    test = start(client)
    store_for(app).store([{"sensor_id": "a1", "time": 1_700_000_000.0, "value": 2.5}])

    response = client.get(f"/api/tests/{test['id']}/export.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert f"test-{test['id']}.csv" in response.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows == [
        ["time_utc", "epoch_s", "sensor", "value", "unit"],
        ["2023-11-14T22:13:20.000+00:00", "1700000000.000", "Pressure", "2.5", "bar"],
    ]


def test_screens_are_told_when_a_test_starts_and_stops(client: TestClient) -> None:
    with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
        test = start(client)
        assert screen.receive_json() == {"type": "test_started", "test": test}
        stopped = client.post(f"/api/tests/{test['id']}/stop").json()
        assert screen.receive_json() == {"type": "test_stopped", "test": stopped}
