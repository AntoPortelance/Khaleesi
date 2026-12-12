import queue
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from khaleesi.app import create_app
from khaleesi.auth import hash_password
from khaleesi.config import Settings
from khaleesi.measurements import MeasurementStore
from tests.conftest import CREDENTIALS, ORIGIN, PASSWORD, USERNAME

EVENT = {
    "type": "sensor_readings",
    "timestamp": "2026-12-09T08:00:00+00:00",
    "simulated": True,
    "readings": [{"id": "a1", "value": 4.2, "status": "ok"}],
}


def test_history_returns_the_recent_values_of_each_sensor(client: TestClient, app: FastAPI) -> None:
    app.state.devices.add_sensor(
        {"id": "a1", "name": "Pressure", "kind": "analog", "x": 0.1, "y": 0.1}
    )
    app.state.devices.add_sensor(
        {"id": "a2", "name": "Level", "kind": "analog", "x": 0.2, "y": 0.2}
    )
    now = time.time()
    MeasurementStore(app.state.db, lambda: app.state.devices.list_devices()["sensors"]).store(
        [
            {"sensor_id": "a1", "time": now - 20, "value": 1.0},
            {"sensor_id": "a1", "time": now - 10, "value": 2.0},
            {"sensor_id": "a2", "time": now - 5, "value": 7.5},
            {"sensor_id": "a1", "time": now - 1000, "value": 99.0},
        ]
    )

    body = client.get("/api/readings", params={"window": 300}).json()

    assert body["now"] == pytest.approx(now, abs=5)
    assert [value for _, value in body["readings"]["a1"]] == [1.0, 2.0]
    assert [value for _, value in body["readings"]["a2"]] == [7.5]


def test_history_is_empty_without_measurements(client: TestClient) -> None:
    assert client.get("/api/readings").json()["readings"] == {}


@pytest.mark.parametrize("window", [0, -1, 3601])
def test_history_refuses_an_unreasonable_window(client: TestClient, window: int) -> None:
    assert client.get("/api/readings", params={"window": window}).status_code == 422


def test_acquisition_readings_reach_the_screens(monkeypatch, tmp_path) -> None:
    created = []

    class FakeAcquisition:
        def __init__(self, *args, **kwargs) -> None:
            self.telemetry_queue: queue.Queue = queue.Queue()
            self.started = self.stopped = False
            created.append(self)

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

    monkeypatch.setattr("khaleesi.app.AcquisitionService", FakeAcquisition)
    settings = Settings(data_dir=tmp_path, cookie_secure=False, acquisition="simulate")
    application = create_app(settings)
    application.state.db.create_user(USERNAME, hash_password(PASSWORD))

    with TestClient(application) as client:
        client.post("/api/auth/login", json=CREDENTIALS)
        with client.websocket_connect("/ws/events", headers=ORIGIN) as screen:
            created[0].telemetry_queue.put(EVENT)
            assert screen.receive_json() == EVENT

    assert created[0].started
    assert created[0].stopped


def test_acquisition_is_off_by_default() -> None:
    assert Settings().acquisition == "off"


def test_unknown_acquisition_mode_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="KHALEESI_ACQUISITION"):
        create_app(Settings(data_dir=tmp_path, acquisition="banana"))
