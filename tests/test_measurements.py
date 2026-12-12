import pytest

from khaleesi.database import Database
from khaleesi.measurements import MeasurementStore

SENSORS = [
    {"id": "s1", "name": "Pressure"},
    {"id": "s2", "name": "Level"},
]


@pytest.fixture
def database(tmp_path) -> Database:
    database = Database(tmp_path / "khaleesi.db")
    database.initialize()
    return database


def test_every_sensor_gets_its_database_row_when_first_stored(database: Database) -> None:
    store = MeasurementStore(database, lambda: SENSORS)

    store.store([{"sensor_id": "s1", "time": 10.0, "value": 1.5}])

    assert sorted(row["name"] for row in database.list_sensors()) == ["Level", "Pressure"]
    assert database.query_measurements()[0]["value"] == 1.5


def test_history_is_returned_under_the_text_ids(database: Database) -> None:
    store = MeasurementStore(database, lambda: SENSORS)
    store.store(
        [
            {"sensor_id": "s1", "time": 10.0, "value": 1.0},
            {"sensor_id": "s2", "time": 10.0, "value": 2.0},
            {"sensor_id": "s1", "time": 11.0, "value": 3.0},
        ]
    )

    assert store.history(since=0) == {"s1": [[10.0, 1.0], [11.0, 3.0]], "s2": [[10.0, 2.0]]}
    assert store.history(since=10.5) == {"s1": [[11.0, 3.0]]}


def test_the_same_sensor_keeps_its_row_across_restarts(database: Database) -> None:
    MeasurementStore(database, lambda: SENSORS).store(
        [{"sensor_id": "s1", "time": 1.0, "value": 1}]
    )
    MeasurementStore(database, lambda: SENSORS).store(
        [{"sensor_id": "s1", "time": 2.0, "value": 2}]
    )

    assert len(database.list_sensors()) == 2


def test_two_sensors_with_the_same_name_keep_separate_series(database: Database) -> None:
    twins = [{"id": "a", "name": "Probe"}, {"id": "b", "name": "Probe"}]
    store = MeasurementStore(database, lambda: twins)
    store.store(
        [
            {"sensor_id": "a", "time": 1.0, "value": 10.0},
            {"sensor_id": "b", "time": 1.0, "value": 20.0},
        ]
    )

    assert store.history(since=0) == {"a": [[1.0, 10.0]], "b": [[1.0, 20.0]]}


def test_a_sensor_that_is_not_configured_is_ignored(database: Database) -> None:
    store = MeasurementStore(database, lambda: SENSORS)

    store.store([{"sensor_id": "gone", "time": 1.0, "value": 1.0}])

    assert database.query_measurements() == []


def test_history_without_measurements_is_empty(database: Database) -> None:
    assert MeasurementStore(database, lambda: SENSORS).history(since=0) == {}
