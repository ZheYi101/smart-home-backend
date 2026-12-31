from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError

from app.api.auth import access_error, build_auth_router
from app.application.accounts import Accounts
from app.domain.accounts import AccessError
from app.persistence.accounts import SQLiteAccounts
from app.api.devices import build_device_router, device_error
from app.api.environment import build_environment_router
from app.api.health import build_health_router
from app.api.layout import build_layout_router, invalid_request, layout_error
from app.api.robot import build_robot_router, robot_error
from app.api.scenes import build_scene_router, scene_error
from app.api.state import build_state_router
from app.api.vision import build_vision_router, vision_error
from app.application.vision import RecognizeLayout
from app.domain.vision import VisionError
from app.integrations.local_photo import LocalPhoto
from app.integrations.vision import ChatVision, providers
from app.application.health import GetSystemHealth
from app.application.layout import LayoutError
from app.domain.devices import DeviceError
from app.domain.robot import RobotError
from app.domain.scenes import SceneError
from app.persistence.sqlite import SQLiteDatabase
from app.workspaces import Workspaces

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def create_app(database_path: Path | None = None) -> FastAPI:
    path = database_path or Path(
        os.getenv("SMART_HOME_DB_PATH", str(PROJECT_ROOT / "data" / "smart-home.sqlite3"))
    )
    database = SQLiteDatabase(path)
    workspaces = Workspaces(database)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        database.initialize()
        workspaces.recover()
        try:
            yield
        finally:
            await workspaces.shutdown()

    app = FastAPI(
        title="智能家居系统",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    accounts = Accounts(SQLiteAccounts(database))
    app.state.accounts = accounts
    app.state.workspaces = workspaces
    app.add_exception_handler(AccessError, access_error)
    app.add_exception_handler(VisionError, vision_error)
    app.add_exception_handler(LayoutError, layout_error)
    app.add_exception_handler(DeviceError, device_error)
    app.add_exception_handler(SceneError, scene_error)
    app.add_exception_handler(RobotError, robot_error)
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.include_router(build_health_router(GetSystemHealth(database)), prefix="/api")
    app.include_router(build_auth_router(accounts), prefix="/api")
    options = providers()
    local = LocalPhoto(path.resolve().parent / "vision-models")
    vision = RecognizeLayout(ChatVision(options), local)
    app.include_router(build_vision_router(vision, options), prefix="/api")
    for router in (build_layout_router(), build_device_router(), build_scene_router(),
                   build_environment_router(), build_robot_router()):
        app.include_router(router, prefix="/api")
    app.include_router(build_state_router(workspaces, accounts))

    @app.middleware("http")
    async def changed(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        workspace = getattr(request.state, "workspace", None)
        if workspace and request.method in {"POST", "PUT", "PATCH"} and 200 <= response.status_code < 300:
            events = workspace.events
            path = request.url.path
            if path == "/api/home" or path.startswith("/api/floors/"):
                events.publish("workspace.changed", {"scope": "layout"})
                parts = path.split("/")
                if path == "/api/home":
                    workspace.robots.on_home_changed()
                elif len(parts) >= 4 and parts[2] == "floors" and parts[3]:
                    workspace.robots.on_layout_changed(parts[3])
            elif path.startswith(("/api/item-types", "/api/device-types")):
                events.publish("workspace.changed", {"scope": "catalog"})
            elif path == "/api/scenes" or (path.startswith("/api/scenes/") and request.method == "PUT"):
                events.publish("workspace.changed", {"scope": "scenes"})
        return response

    return app
