from fastapi import APIRouter, Depends, Query, Request, status

from app.api.auth import require_admin
from app.workspaces import CurrentWorkspace
from app.domain.environment import (
    EnvironmentHistory, EnvironmentList, EnvironmentReading, InjectEnvironment, ResumeAutomation, RoomAutomation,
)


def build_environment_router() -> APIRouter:
    router = APIRouter(tags=["环境"])

    @router.get("/env/latest")
    def latest_environment(workspace: CurrentWorkspace) -> EnvironmentList:
        return EnvironmentList(items=workspace.environment.latest())

    @router.get("/env/rooms/{room_id}/history")
    def history(
        room_id: str, workspace: CurrentWorkspace, limit: int = Query(default=20, ge=1, le=100),
    ) -> EnvironmentHistory:
        return workspace.environment.history(room_id, limit)

    @router.put("/env/rooms/{room_id}/automation", dependencies=[Depends(require_admin)])
    async def configure(
        room_id: str, request: RoomAutomation, workspace: CurrentWorkspace, http: Request,
    ) -> EnvironmentReading:
        return await workspace.environment.configure(room_id, request, http.state.user.id)

    @router.post("/env/rooms/{room_id}/devices/{device_id}/resume", dependencies=[Depends(require_admin)])
    async def resume(
        room_id: str, device_id: str, request: ResumeAutomation, workspace: CurrentWorkspace, http: Request,
    ) -> EnvironmentReading:
        return await workspace.environment.resume(room_id, device_id, request.version, http.state.user.id)

    @router.post("/simulation/environment", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    async def inject_environment(workspace: CurrentWorkspace, request: InjectEnvironment, http: Request) -> EnvironmentReading:
        return await workspace.environment.inject(request, actor_id=http.state.user.id)

    return router
