from fastapi import Depends, APIRouter, Query, Request, status
from fastapi.responses import JSONResponse

from app.api.auth import require_admin
from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.domain.environment import TemperatureSessionList
from app.domain.scenes import (
    CreateScene,
    RunScene,
    SaveScene,
    Scene,
    SceneError,
    SceneList,
    SceneRun,
    SceneRunAccepted,
    SceneRunList,
)


async def scene_error(_: Request, error: SceneError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content={
        "code": error.code, "message": str(error), "details": error.details,
    })


def build_scene_router(scenes: ManageScenes, temperature: TemperatureService) -> APIRouter:
    router = APIRouter(tags=["场景"])

    @router.get("/scenes")
    def list_scenes() -> SceneList:
        return SceneList(items=scenes.list())

    @router.post("/scenes", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_scene(request: CreateScene) -> Scene:
        return scenes.create(request)

    @router.put("/scenes/{sceneId}", dependencies=[Depends(require_admin)])
    def save_scene(sceneId: str, request: SaveScene) -> Scene:
        return scenes.save(sceneId, request)

    @router.post("/scenes/{sceneId}/run", status_code=status.HTTP_202_ACCEPTED)
    async def run_scene(sceneId: str, request: RunScene, http: Request) -> SceneRunAccepted:
        return scenes.run(sceneId, request, actor_id=http.state.user.id)

    @router.get("/scenes/{sceneId}/runs")
    def scene_runs(
        sceneId: str,
        limit: int = Query(default=10, ge=1, le=50),
    ) -> SceneRunList:
        return SceneRunList(items=scenes.runs(sceneId, limit))

    @router.get("/scene-runs/{runId}")
    def scene_run(runId: str) -> SceneRun:
        return scenes.get_run(runId)

    @router.get("/temperature/sessions")
    def temperature_sessions(roomId: str | None = None) -> TemperatureSessionList:
        return TemperatureSessionList(items=temperature.sessions(roomId))

    return router
