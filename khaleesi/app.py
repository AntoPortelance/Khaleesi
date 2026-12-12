"""Builds the FastAPI application and serves the web interface."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from khaleesi import (
    actuators,
    auth,
    bench,
    checklist,
    devices,
    events,
    readings,
    recordings,
    tabs,
)
from khaleesi.acquisition import AcquisitionService
from khaleesi.commands import (
    ActuatorNotFoundError,
    CommandService,
    DeviceBusyError,
    InvalidTargetError,
    SensorNotFoundError,
)
from khaleesi.config import Settings
from khaleesi.database import Database, TestRunningError
from khaleesi.device_store import (
    DeviceStore,
    InvalidSettingError,
    LastTabError,
    TabNotFoundError,
    WiringConflictError,
)

_WEB_DIR = Path(__file__).parent / "web"
_ACQUISITION_MODES = ("off", "simulate", "hardware")

_ERROR_RESPONSES = {
    ActuatorNotFoundError: (404, "This actuator no longer exists"),
    SensorNotFoundError: (404, "This sensor no longer exists"),
    DeviceBusyError: (409, "Another operation is in progress on this device"),
    InvalidTargetError: (422, "This state is not valid for this actuator"),
    TabNotFoundError: (404, "No tab of this type has this identifier"),
    LastTabError: (409, "The last tab cannot be deleted"),
    TestRunningError: (409, "A test is already being recorded"),
}


def _register_error_handlers(app: FastAPI) -> None:
    def handler_for(status_code: int, detail: str):
        async def handle(_: Request, __: Exception) -> JSONResponse:
            return JSONResponse(status_code=status_code, content={"detail": detail})

        return handle

    for error_type, (status_code, detail) in _ERROR_RESPONSES.items():
        app.add_exception_handler(error_type, handler_for(status_code, detail))

    # The message starts with the field it is about, e.g. "pin: GPIO 4 is already used".
    async def refuse_setting(_: Request, error: InvalidSettingError) -> JSONResponse:
        status_code = 409 if isinstance(error, WiringConflictError) else 422
        return JSONResponse(status_code=status_code, content={"detail": str(error)})

    # A change that makes a stored record invalid, found when the whole record is checked.
    async def refuse_record(_: Request, error: ValidationError) -> JSONResponse:
        problems = error.errors(include_url=False, include_context=False, include_input=False)
        return JSONResponse(status_code=422, content={"detail": problems})

    app.add_exception_handler(InvalidSettingError, refuse_setting)
    app.add_exception_handler(ValidationError, refuse_record)


def _acquisition_lifespan(settings: Settings):
    """Runs the acquisition process, and forwards its readings to the screens, with the app."""
    if settings.acquisition not in _ACQUISITION_MODES:
        raise ValueError(f"KHALEESI_ACQUISITION must be one of {', '.join(_ACQUISITION_MODES)}")
    acquisition = None
    if settings.acquisition != "off":
        acquisition = AcquisitionService(
            settings.devices_path, settings.db_path, simulate=settings.acquisition == "simulate"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if acquisition is None:
            yield
            return
        acquisition.start()
        forwarder = asyncio.create_task(
            readings.forward_telemetry(acquisition.telemetry_queue, app.state.hub)
        )
        try:
            yield
        finally:
            forwarder.cancel()
            with suppress(asyncio.CancelledError):
                await forwarder
            await asyncio.to_thread(acquisition.stop)

    return lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(settings.db_path)
    database.initialize()
    device_store = DeviceStore(settings.devices_path)
    device_store.initialize()
    # Every actuator starts the session in its default state.
    device_store.reset_actuators("system", datetime.now(UTC).isoformat())

    app = FastAPI(
        title="Khaleesi",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_acquisition_lifespan(settings),
    )
    app.state.settings = settings
    app.state.db = database
    app.state.devices = device_store
    app.state.sessions = auth.SessionManager(settings.session_hours * 3600)
    app.state.throttle = auth.LoginThrottle(
        settings.login_max_failures, settings.login_block_seconds
    )
    app.state.hub = events.EventHub(app.state.sessions)
    app.state.commands = CommandService(device_store, app.state.hub)

    _register_error_handlers(app)
    for module in (auth, actuators, bench, checklist, devices, events, readings, recordings, tabs):
        app.include_router(module.router)
    app.include_router(actuators.safety_router)

    def is_logged_in(request: Request) -> bool:
        return app.state.sessions.get(request.cookies.get(auth.SESSION_COOKIE)) is not None

    @app.get("/", include_in_schema=False)
    async def index(request: Request) -> Response:
        if not is_logged_in(request):
            return RedirectResponse("/login", status_code=303)
        return FileResponse(_WEB_DIR / "index.html")

    @app.get("/login", include_in_schema=False)
    async def login_page(request: Request) -> Response:
        if is_logged_in(request):
            return RedirectResponse("/", status_code=303)
        return FileResponse(_WEB_DIR / "login.html")

    app.mount("/css", StaticFiles(directory=_WEB_DIR / "css"), name="css")
    app.mount("/js", StaticFiles(directory=_WEB_DIR / "js"), name="js")
    return app
