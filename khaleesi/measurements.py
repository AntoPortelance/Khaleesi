"""Stores and reads sensor measurements, using the sensor identities of the database.

The test stand knows its sensors by a text id (devices.json), while the database gives each
sensor a numeric id. A sensor is matched to its database row by name: the first sensor with
a given name takes the first database row with that name, and a missing row is created.
Renaming a sensor therefore starts a new series of measurements.
"""

from collections import defaultdict
from collections.abc import Callable

from khaleesi.database import Database


class MeasurementStore:
    def __init__(self, database: Database, list_sensors: Callable[[], list[dict]]) -> None:
        self._database = database
        self._list_sensors = list_sensors

    def _match(self, create: bool) -> dict[str, int]:
        """Returns the database id of each sensor of the test stand, by its text id."""
        rows = sorted(self._database.list_sensors(), key=lambda row: row["id"])
        free: dict[str, list[int]] = defaultdict(list)
        for row in rows:
            free[row["name"]].append(row["id"])
        matched: dict[str, int] = {}
        for sensor in self._list_sensors():
            if free[sensor["name"]]:
                matched[sensor["id"]] = free[sensor["name"]].pop(0)
            elif create:
                matched[sensor["id"]] = self._database.add_sensor(sensor["name"])["id"]
        return matched

    def store(self, rows: list[dict]) -> None:
        """Stores [{"sensor_id": text id, "time": epoch seconds, "value": number}]."""
        matched = self._match(create=True)
        batch = [
            {
                "sensor_id": matched[row["sensor_id"]],
                "timestamp": round(row["time"], 3),
                "value": row["value"],
            }
            for row in rows
            if row["sensor_id"] in matched
        ]
        if batch:
            self._database.insert_measurements(None, batch)

    def history(self, since: float) -> dict[str, list[list[float]]]:
        """Returns {text id: [[time, value], ...]} for the measurements taken after `since`."""
        matched = self._match(create=False)
        text_id = {database_id: sensor_id for sensor_id, database_id in matched.items()}
        history: dict[str, list[list[float]]] = defaultdict(list)
        for row in self._database.query_measurements(t_start=since):
            if row["sensor_id"] in text_id:
                history[text_id[row["sensor_id"]]].append([row["timestamp"], row["value"]])
        return dict(history)
