from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from app.api.devices import build_device_router, device_error
from app.api.environment import build_environment_router
from app.api.health import build_health_router
from app.api.layout import build_layout_router, invalid_request, layout_error
from app.api.scenes import build_scene_router, scene_error
from app.api.state import build_state_router
from app.application.devices import ManageDevices
from app.application.environment import ManageEnvironment
from app.application.health import GetSystemHealth
from app.application.layout import LayoutError, ManageLayout
from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.devices import DeviceError
from app.domain.scenes import SceneError
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import SQLiteDatabase

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def create_app(database_path: Path | None = None) -> FastAPI:
    path = database_path or Path(
        os.getenv("SMART_HOME_DB_PATH", str(PROJECT_ROOT / "data" / "smart-home.sqlite3"))
    )
    database = SQLiteDatabase(path)
    layout_repository = SQLiteLayoutRepository(database)
    item_locations = layout_repository.item_locations
    device_repository = SQLiteDeviceRepository(database, item_locations)
    scene_repository = SQLiteSceneRepository(database, item_locations)
    environment_repository = SQLiteEnvironmentRepository(database)
    events = EventBus()
    adapter = SimulatedDeviceAdapter()
    control = DeviceControlService(device_repository, adapter, events)
    temperature = TemperatureService(environment_repository, device_repository, control, events)
    devices = ManageDevices(
        device_repository, control, adapter, events, temperature.end_for_manual,
    )
    scenes = ManageScenes(scene_repository, device_repository, control, temperature, events)
    environment = ManageEnvironment(environment_repository, temperature, events)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        database.initialize()
        device_repository.recover_interrupted_commands()
        scene_repository.recover_interrupted_runs()
        yield
        await control.shutdown()

    app = FastAPI(
        title="智能家居系统",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.add_exception_handler(LayoutError, layout_error)
    app.add_exception_handler(DeviceError, device_error)
    app.add_exception_handler(SceneError, scene_error)
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.include_router(build_health_router(GetSystemHealth(database)), prefix="/api")
    app.include_router(build_layout_router(ManageLayout(layout_repository)), prefix="/api")
    app.include_router(build_device_router(devices), prefix="/api")
    app.include_router(build_scene_router(scenes, temperature), prefix="/api")
    app.include_router(build_environment_router(environment), prefix="/api")
    app.include_router(build_state_router(events, device_repository))
    return app
