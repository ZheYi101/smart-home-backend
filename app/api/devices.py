from fastapi import Depends, APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse

from app.api.auth import require_admin
from app.workspaces import CurrentWorkspace
from app.domain.devices import (
    CommandRequest,
    CommandView,
    DeviceError,
    DeviceList,
    DeviceSnapshot,
    FaultRequest,
    HistoryView,
    OnlineRequest,
)


async def device_error(_: Request, error: DeviceError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content={
        "code": error.code, "message": str(error), "details": error.details,
    })


def build_device_router() -> APIRouter:
    router = APIRouter(tags=["设备"])

    @router.get("/devices")
    def list_devices(
        workspace: CurrentWorkspace,
        floorId: str | None = None,
        roomId: str | None = None,
        typeId: str | None = None,
    ) -> DeviceList:
        return DeviceList(items=workspace.devices.list(floorId, roomId, typeId))

    @router.get("/devices/{deviceId}")
    def get_device(workspace: CurrentWorkspace, deviceId: str) -> DeviceSnapshot:
        return workspace.devices.snapshot(deviceId)

    @router.post("/devices/{deviceId}/commands", status_code=status.HTTP_202_ACCEPTED)
    async def submit_command(
        workspace: CurrentWorkspace,
        deviceId: str,
        request: CommandRequest,
        http: Request,
        response: Response,
    ) -> CommandView:
        result = await workspace.devices.submit(deviceId, request, actor_id=http.state.user.id)
        if not result.created and result.command.status in ("succeeded", "failed", "timed_out"):
            response.status_code = status.HTTP_200_OK
        return result.command

    @router.get("/devices/{deviceId}/commands/{requestId}")
    def get_command(workspace: CurrentWorkspace, deviceId: str, requestId: str) -> CommandView:
        return workspace.devices.command(deviceId, requestId)

    @router.get("/devices/{deviceId}/history")
    def device_history(
        workspace: CurrentWorkspace,
        deviceId: str,
        from_: str | None = Query(default=None, alias="from"),
        to: str | None = None,
        limit: int = Query(default=50, ge=1, le=500),
    ) -> HistoryView:
        return workspace.devices.history(deviceId, from_, to, limit)

    @router.post("/simulation/devices/{deviceId}/online", dependencies=[Depends(require_admin)])
    def set_device_online(workspace: CurrentWorkspace, deviceId: str, request: OnlineRequest) -> DeviceSnapshot:
        return workspace.devices.set_online(deviceId, request.online)

    @router.get("/simulation/devices/{deviceId}/fault", dependencies=[Depends(require_admin)])
    async def get_device_fault(workspace: CurrentWorkspace, deviceId: str) -> dict:
        return workspace.devices.fault(deviceId)

    @router.post("/simulation/devices/{deviceId}/fault", dependencies=[Depends(require_admin)])
    async def set_device_fault(workspace: CurrentWorkspace, deviceId: str, request: FaultRequest) -> dict:
        return workspace.devices.set_fault(deviceId, request.fail_next, request.delay_ms)

    return router
