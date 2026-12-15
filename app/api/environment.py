from fastapi import APIRouter, Depends, Request, status

from app.api.auth import require_admin
from app.workspaces import CurrentWorkspace
from app.domain.environment import EnvironmentList, EnvironmentReading, InjectEnvironment


def build_environment_router() -> APIRouter:
    router = APIRouter(tags=["环境"])

    @router.get("/env/latest")
    def latest_environment(workspace: CurrentWorkspace) -> EnvironmentList:
        return EnvironmentList(items=workspace.environment.latest())

    @router.post("/simulation/environment", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    async def inject_environment(workspace: CurrentWorkspace, request: InjectEnvironment, http: Request) -> EnvironmentReading:
        return await workspace.environment.inject(request, actor_id=http.state.user.id)

    return router
