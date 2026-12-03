from fastapi import APIRouter, status

from app.application.environment import ManageEnvironment
from app.domain.environment import EnvironmentList, EnvironmentReading, InjectEnvironment


def build_environment_router(environment: ManageEnvironment) -> APIRouter:
    router = APIRouter(tags=["环境"])

    @router.get("/env/latest")
    def latest_environment() -> EnvironmentList:
        return EnvironmentList(items=environment.latest())

    @router.post("/simulation/environment", status_code=status.HTTP_201_CREATED)
    async def inject_environment(request: InjectEnvironment) -> EnvironmentReading:
        return environment.inject(request)

    return router
