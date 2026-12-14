from fastapi import APIRouter, Depends, Request, status

from app.api.auth import require_admin
from app.application.environment import ManageEnvironment
from app.domain.environment import EnvironmentList, EnvironmentReading, InjectEnvironment


def build_environment_router(environment: ManageEnvironment) -> APIRouter:
    router = APIRouter(tags=["环境"])

    @router.get("/env/latest")
    def latest_environment() -> EnvironmentList:
        return EnvironmentList(items=environment.latest())

    @router.post("/simulation/environment", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    async def inject_environment(request: InjectEnvironment, http: Request) -> EnvironmentReading:
        return await environment.inject(request, actor_id=http.state.user.id)

    return router
