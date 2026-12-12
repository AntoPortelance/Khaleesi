import math
import queue
import threading

import pytest

from khaleesi.acquisition import Worker, reading_status, simulate_sensor

ANALOG = {"id": "a1", "name": "PT-1", "kind": "analog", "min": 0.0, "max": 10.0}
DIGITAL = {"id": "d1", "name": "LS-1", "kind": "digital"}
SENSORS = [ANALOG, DIGITAL]


def make_worker(
    simulate: bool = True, store=lambda rows: None, stop: threading.Event | None = None
) -> tuple[Worker, queue.Queue]:
    telemetry: queue.Queue = queue.Queue(maxsize=3)
    worker = Worker(telemetry, stop or threading.Event(), lambda: SENSORS, store, simulate)
    return worker, telemetry


@pytest.mark.parametrize(
    ("value", "status"),
    [(5.0, "ok"), (0.0, "ok"), (10.0, "ok"), (-0.1, "low"), (10.1, "high")],
)
def test_analog_readings_are_checked_against_the_range(value: float, status: str) -> None:
    assert reading_status(ANALOG, value) == status


@pytest.mark.parametrize("value", [None, math.nan, math.inf])
def test_readings_without_a_number_are_invalid(value: float | None) -> None:
    assert reading_status(ANALOG, value) == "invalid"


def test_simulated_values_stay_in_the_range_of_the_sensor() -> None:
    for second in range(0, 600, 7):
        assert 0 <= simulate_sensor(ANALOG, second) <= 10
        assert simulate_sensor(DIGITAL, second) in (0.0, 1.0)


def test_a_batch_is_published_as_a_sensor_readings_event() -> None:
    worker, telemetry = make_worker()
    worker.publish_telemetry(1_700_000_000.0, worker.sample_sensors(1_700_000_000.0))

    event = telemetry.get_nowait()
    assert event["type"] == "sensor_readings"
    assert event["simulated"] is True
    assert event["timestamp"] == "2023-11-14T22:13:20+00:00"
    assert [reading["id"] for reading in event["readings"]] == ["a1", "d1"]
    assert all(reading["status"] == "ok" for reading in event["readings"])


def test_a_sensor_that_cannot_be_read_is_invalid_and_not_stored() -> None:
    stored: list[dict] = []
    worker, _ = make_worker(simulate=False, store=stored.extend)

    readings = worker.sample_sensors(1.0)
    worker.record_measurements(1.0, readings)

    assert [(r["value"], r["status"]) for r in readings] == [(None, "invalid")] * 2
    assert stored == []


def test_valid_values_are_stored_with_their_time() -> None:
    stored: list[dict] = []
    worker, _ = make_worker(store=stored.extend)

    worker.record_measurements(42.0, [{"id": "a1", "value": 3.5, "status": "ok"}])

    assert stored == [{"sensor_id": "a1", "time": 42.0, "value": 3.5}]


def test_a_storage_failure_does_not_stop_the_readings() -> None:
    def broken(rows: list[dict]) -> None:
        raise OSError("disk full")

    worker, _ = make_worker(store=broken)
    worker.record_measurements(1.0, worker.sample_sensors(1.0))


def test_a_full_queue_drops_the_batch_instead_of_waiting() -> None:
    worker, telemetry = make_worker()
    for _ in range(5):
        worker.publish_telemetry(1.0, worker.sample_sensors(1.0))
    assert telemetry.qsize() == 3


def test_the_loop_publishes_and_stores_until_it_is_stopped() -> None:
    stop = threading.Event()
    stored: list[dict] = []

    def store(rows: list[dict]) -> None:
        stored.extend(rows)
        stop.set()

    worker, telemetry = make_worker(store=store, stop=stop)
    worker.run()

    assert telemetry.get_nowait()["type"] == "sensor_readings"
    assert {row["sensor_id"] for row in stored} == {"a1", "d1"}
