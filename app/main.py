from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import FastAPI

from app.api.health import build_health_router
from app.application.health import GetSystemHealth
from app.persistence.sqlite import SQLiteDatabase

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def create_app(database_path: Path | None = None) -> FastAPI:
    path = database_path or Path(
        os.getenv("SMART_HOME_DB_PATH", str(PROJECT_ROOT / "data" / "smart-home.sqlite3"))
    )
    database = SQLiteDatabase(path)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        database.initialize()
        yield

    app = FastAPI(
        title="智能家居系统",
        lifespan=lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.include_router(build_health_router(GetSystemHealth(database)), prefix="/api")
    return app
