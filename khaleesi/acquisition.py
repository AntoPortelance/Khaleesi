"""Sensor acquisition, running in its own process.

It is separate from the web server so that display traffic cannot slow down measurements.
The process reads every sensor on its channel about 10 times per second, converts the
reading with the sensor's formula, stores a reduced-rate copy in the database (attached to
the test being recorded, if any), and hands each batch to the server through a ``multiprocessing`` queue as a
``sensor_readings`` event, which the server broadcasts to the browsers.
"""

import logging
import math
import multiprocessing
import queue
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Event
from pathlib import Path

from khaleesi.database import Database
from khaleesi.device_store import DeviceStore
from khaleesi.formula import FormulaError, apply_formula
from khaleesi.measurements import MeasurementStore

log = logging.getLogger("khaleesi.acquisition")

SAMPLE_PERIOD_S = 0.1  # every sensor is read, and shown, about 10 times per second
RECORD_PERIOD_S = 0.5  # measurements are stored twice per second
SENSOR_REFRESH_S = 2.0  # the sensor list is reloaded, so that new sensors are picked up
QUEUE_SIZE = 200  # 20 s of display data; an older batch is dropped rather than delay the rest


class SensorReadError(Exception):
    """The sensor cannot give a value: it is not wired, or its reading cannot be converted."""


def read_raw(sensor: dict) -> float:
    """Reads the raw signal on the sensor's channel from the hardware.

    For an analog sensor this is the ADC channel's value, for a digital one the level of its
    GPIO pin (0 or 1). Not implemented yet: this is where the ADC or GPIO of the test stand
    will be read. Until then, start the server with KHALEESI_ACQUISITION=simulate.
    """
    raise NotImplementedError("Sensor hardware is not connected yet")


def _simulated_value(sensor: dict, stamp: float) -> float:
    """A believable converted value, which follows the sensor's channel and normal range."""
    phase = (sensor["channel"] * 7) % 60
    if sensor["kind"] == "digital":
        return float(int((stamp + phase) / 10) % 2)
    low, high = sensor.get("min"), sensor.get("max")
    if low is not None and high is not None:
        centre, amplitude = (low + high) / 2, (high - low) / 4
    else:
        centre, amplitude = 5.0, 2.0
    wave = math.sin((stamp + phase) / 20)
    return centre + amplitude * wave + random.uniform(-0.02, 0.02) * amplitude


def _raw_for(formula: str, value: float) -> float:
    """The raw reading that a linear formula turns into `value`.

    Other formulas are applied as they are, so their simulated values may leave the range.
    """
    try:
        offset = apply_formula(formula, 0.0)
        slope = apply_formula(formula, 1.0) - offset
    except FormulaError:
        return value
    return (value - offset) / slope if slope else value


def simulate_raw(sensor: dict, stamp: float) -> float:
    """The raw signal a sensor would send on its channel, for development without a stand.

    It is built so that, once the sensor's formula is applied, the value moves inside the
    sensor's normal range: the conversion runs exactly as it will with the hardware.
    """
    value = _simulated_value(sensor, stamp)
    if sensor["kind"] == "analog" and sensor.get("formula"):
        return _raw_for(sensor["formula"], value)
    return value


def convert(sensor: dict, raw: float) -> float:
    """Turns a raw reading into the sensor's value: its formula for an analog sensor, 0 or 1
    for a digital one."""
    if sensor["kind"] == "digital":
        return 1.0 if raw else 0.0
    try:
        return apply_formula(sensor.get("formula") or "", raw)
    except FormulaError as error:
        raise SensorReadError(f"formula {sensor.get('formula')!r}: {error}") from error


def measure(sensor: dict, stamp: float, simulate: bool) -> tuple[float, float]:
    """Reads a sensor on its channel and converts the reading. Returns (raw, value)."""
    if sensor.get("channel") is None:
        raise SensorReadError("no channel is set")
    raw = float(simulate_raw(sensor, stamp) if simulate else read_raw(sensor))
    return raw, convert(sensor, raw)


def reading_status(sensor: dict, value: float | None) -> str:
    """Returns "ok", "low" or "high" against the normal range, or "invalid" without a number."""
    if value is None or not math.isfinite(value):
        return "invalid"
    if sensor["kind"] == "analog":
        low, high = sensor.get("min"), sensor.get("max")
        if low is not None and value < low:
            return "low"
        if high is not None and value > high:
            return "high"
    return "ok"


class Worker:
    """What the acquisition process does: sample, store, and publish."""

    def __init__(
        self,
        telemetry_queue: Queue,
        stop_event: Event,
        list_sensors: Callable[[], list[dict]],
        store_measurements: Callable[[list[dict]], None],
        simulate: bool,
    ) -> None:
        self._queue = telemetry_queue
        self._stop = stop_event
        self._list_sensors = list_sensors
        self._store = store_measurements
        self._simulate = simulate
        self._sensors: list[dict] = []
        self._sensors_loaded = float("-inf")
        self._failing: set[str] = set()

    def _current_sensors(self) -> list[dict]:
        if time.monotonic() - self._sensors_loaded > SENSOR_REFRESH_S:
            try:
                self._sensors = self._list_sensors()
            except Exception:
                log.exception("Cannot reload the sensors, keeping the previous list")
            self._sensors_loaded = time.monotonic()
        return self._sensors

    def sample_sensors(self, stamp: float) -> list[dict]:
        """Reads every configured sensor once on its channel and applies its formula.

        A sensor that cannot be read or converted is "invalid".
        """
        readings = []
        for sensor in self._current_sensors():
            try:
                raw, value = measure(sensor, stamp, self._simulate)
            except Exception as error:
                raw = value = None
                if sensor["id"] not in self._failing:  # said once, not ten times per second
                    self._failing.add(sensor["id"])
                    log.error("Cannot read sensor %s: %s", sensor["name"], error)
            else:
                self._failing.discard(sensor["id"])
            readings.append(
                {
                    "id": sensor["id"],
                    "raw": raw,
                    "value": value,
                    "status": reading_status(sensor, value),
                }
            )
        return readings

    def record_measurements(self, stamp: float, readings: list[dict]) -> None:
        """Stores the valid values of a batch. A storage failure never stops the readings."""
        rows = [
            {"sensor_id": reading["id"], "time": stamp, "value": reading["value"]}
            for reading in readings
            if reading["value"] is not None
        ]
        if not rows:
            return
        try:
            self._store(rows)
        except Exception:
            log.exception("Cannot store the measurements")

    def publish_telemetry(self, stamp: float, readings: list[dict]) -> None:
        """Hands a batch to the web server. When the server lags, the batch is dropped."""
        event = {
            "type": "sensor_readings",
            "timestamp": datetime.fromtimestamp(stamp, UTC).isoformat(),
            "simulated": self._simulate,
            "readings": readings,
        }
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            pass

    def run(self) -> None:
        next_record = 0.0
        while not self._stop.is_set():
            started = time.monotonic()
            stamp = time.time()
            readings = self.sample_sensors(stamp)
            if readings:
                self.publish_telemetry(stamp, readings)
                if started >= next_record:
                    self.record_measurements(stamp, readings)
                    next_record = started + RECORD_PERIOD_S
            self._stop.wait(max(0.0, SAMPLE_PERIOD_S - (time.monotonic() - started)))


def run_acquisition_process(
    telemetry_queue: Queue,
    stop_event: Event,
    devices_path: Path,
    db_path: Path,
    simulate: bool,
) -> None:
    """Entry point of the acquisition process."""
    logging.basicConfig(level=logging.INFO)
    devices = DeviceStore(devices_path)
    sensors = lambda: devices.list_devices()["sensors"]  # noqa: E731
    store = MeasurementStore(Database(db_path), sensors)
    worker = Worker(
        telemetry_queue,
        stop_event,
        sensors,
        store.store,
        simulate,
    )
    try:
        worker.run()
    except KeyboardInterrupt:
        pass
    finally:
        # Do not wait for the server to read what is left in the queue.
        telemetry_queue.cancel_join_thread()


class AcquisitionService:
    """Starts and stops the acquisition process from the web server."""

    def __init__(self, devices_path: Path, db_path: Path, simulate: bool) -> None:
        # "spawn" behaves the same on Windows, Linux and the Raspberry Pi.
        context = multiprocessing.get_context("spawn")
        self.telemetry_queue: Queue = context.Queue(maxsize=QUEUE_SIZE)
        self._stop_event = context.Event()
        self._process = context.Process(
            target=run_acquisition_process,
            args=(self.telemetry_queue, self._stop_event, devices_path, db_path, simulate),
            name="khaleesi-acquisition",
            daemon=True,
        )

    def start(self) -> None:
        """Starts the acquisition process."""
        self._process.start()

    def stop(self) -> None:
        """Stops the acquisition process."""
        self._stop_event.set()
        self._process.join(timeout=5)
        if self._process.is_alive():
            self._process.terminate()
