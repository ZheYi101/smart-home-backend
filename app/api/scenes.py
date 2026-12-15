from fastapi import Depends, APIRouter, Query, Request, status
from fastapi.responses import JSONResponse

from app.api.auth import require_admin
from app.workspaces import CurrentWorkspace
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


def build_scene_router() -> APIRouter:
    router = APIRouter(tags=["场景"])

    @router.get("/scenes")
    def list_scenes(workspace: CurrentWorkspace) -> SceneList:
        return SceneList(items=workspace.scenes.list())

    @router.post("/scenes", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_scene(workspace: CurrentWorkspace, request: CreateScene) -> Scene:
        return workspace.scenes.create(request)

    @router.put("/scenes/{sceneId}", dependencies=[Depends(require_admin)])
    def save_scene(workspace: CurrentWorkspace, sceneId: str, request: SaveScene) -> Scene:
        return workspace.scenes.save(sceneId, request)

    @router.post("/scenes/{sceneId}/run", status_code=status.HTTP_202_ACCEPTED)
    async def run_scene(workspace: CurrentWorkspace, sceneId: str, request: RunScene, http: Request) -> SceneRunAccepted:
        return workspace.scenes.run(sceneId, request, actor_id=http.state.user.id)

    @router.get("/scenes/{sceneId}/runs")
    def scene_runs(
        workspace: CurrentWorkspace,
        sceneId: str,
        limit: int = Query(default=10, ge=1, le=50),
    ) -> SceneRunList:
        return SceneRunList(items=workspace.scenes.runs(sceneId, limit))

    @router.get("/scene-runs/{runId}")
    def scene_run(workspace: CurrentWorkspace, runId: str) -> SceneRun:
        return workspace.scenes.get_run(runId)

    @router.get("/temperature/sessions")
    def temperature_sessions(workspace: CurrentWorkspace, roomId: str | None = None) -> TemperatureSessionList:
        return TemperatureSessionList(items=workspace.temperature.sessions(roomId))

    return router
