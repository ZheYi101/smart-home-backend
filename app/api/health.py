from fastapi import APIRouter, Response, status

from app.application.health import GetSystemHealth, SystemHealth


def build_health_router(get_health: GetSystemHealth) -> APIRouter:
    router = APIRouter(tags=["系统"])

    @router.get("/health", response_model=SystemHealth)
    def read_health(response: Response) -> SystemHealth:
        health = get_health.execute()
        if health.status == "unavailable":
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return health

    return router
