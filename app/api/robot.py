from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.api.auth import require_admin
from app.domain.robot import CoveragePlan, PlanPreview, RobotCommand, RobotError, RobotList, RobotState
from app.workspaces import CurrentWorkspace


async def robot_error(_: Request, error: RobotError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content={
        "code": error.code, "message": str(error), "details": error.details,
    })


def build_robot_router() -> APIRouter:
    router = APIRouter(tags=["可移动设备"])

    @router.get("/robots")
    def list_robots(workspace: CurrentWorkspace) -> RobotList:
        return workspace.robots.list()

    @router.get("/robots/{deviceId}")
    def get_robot(deviceId: str, workspace: CurrentWorkspace) -> RobotState:
        return workspace.robots.get(deviceId)

    @router.post("/robots/{deviceId}/plan", dependencies=[Depends(require_admin)])
    def preview_plan(deviceId: str, workspace: CurrentWorkspace, request: PlanPreview | None = None) -> CoveragePlan:
        return workspace.robots.plan(deviceId, request.scope if request else None)

    @router.post("/robots/{deviceId}/commands", dependencies=[Depends(require_admin)])
    async def command(deviceId: str, request: RobotCommand, workspace: CurrentWorkspace) -> RobotState:
        return await workspace.robots.command(deviceId, request.action, request.scope)

    return router
