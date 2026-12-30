from fastapi import Depends, APIRouter, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.auth import require_admin
from app.workspaces import CurrentWorkspace
from app.application.layout import (
    ArchiveImpact,
    CreateDeviceType,
    CreateHome,
    CreateItemType,
    DeviceType,
    ExportItems,
    FloorView,
    HomeView,
    ImportItems,
    ItemType,
    LayoutError,
    LayoutModel,
    MoveItem,
    PreviewArchive,
    SaveDeviceType,
    SaveFloor,
    SaveHome,
    SaveItemType,
)


class FloorList(LayoutModel):
    items: list[FloorView]


class ItemTypeCatalog(LayoutModel):
    items: list[ItemType]


class DeviceTypeCatalog(LayoutModel):
    items: list[DeviceType]


async def layout_error(_: Request, error: LayoutError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content={
        "code": error.code, "message": str(error), "details": error.details,
    })


async def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
    details = [{"location": issue["loc"], "message": issue["msg"], "type": issue["type"]}
               for issue in error.errors()]
    return JSONResponse(status_code=422, content={
        "code": "INVALID_REQUEST", "message": "请求字段无效", "details": details,
    })


def build_layout_router() -> APIRouter:
    router = APIRouter(tags=["户型"])

    @router.get("/home")
    def read_home(workspace: CurrentWorkspace) -> HomeView:
        return workspace.layout.read()

    @router.post("/home", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_home(workspace: CurrentWorkspace, request: CreateHome) -> HomeView:
        return workspace.layout.create(request)

    @router.post("/home/archive-preview", dependencies=[Depends(require_admin)])
    def preview_archive(workspace: CurrentWorkspace, request: PreviewArchive) -> ArchiveImpact:
        return workspace.layout.preview_archive(request)

    @router.put("/home", dependencies=[Depends(require_admin)])
    def save_home(workspace: CurrentWorkspace, request: SaveHome) -> HomeView:
        return workspace.layout.save(request)

    @router.get("/floors")
    def list_floors(workspace: CurrentWorkspace) -> FloorList:
        return FloorList(items=workspace.layout.floors())

    @router.get("/floors/{floorId}/layout")
    def read_floor(workspace: CurrentWorkspace, floorId: str) -> FloorView:
        return workspace.layout.floor(floorId)

    @router.put("/floors/{floorId}/layout", dependencies=[Depends(require_admin)])
    def save_floor(workspace: CurrentWorkspace, floorId: str, request: SaveFloor) -> FloorView:
        return workspace.layout.save_floor(floorId, request)

    @router.patch("/floors/{floorId}/layout/items/{itemId}", dependencies=[Depends(require_admin)])
    def move_item(workspace: CurrentWorkspace, floorId: str, itemId: str, request: MoveItem) -> FloorView:
        return workspace.layout.move_item(floorId, itemId, request)

    @router.get("/floors/{floorId}/items/export")
    def export_items(workspace: CurrentWorkspace, floorId: str, includeOpenings: bool = False) -> ExportItems:
        return workspace.layout.export_items(floorId, include_openings=includeOpenings)

    @router.post("/floors/{floorId}/items/import", dependencies=[Depends(require_admin)])
    def import_items(workspace: CurrentWorkspace, floorId: str, request: ImportItems) -> FloorView:
        return workspace.layout.import_items(floorId, request)

    @router.get("/item-types")
    def list_item_types(workspace: CurrentWorkspace) -> ItemTypeCatalog:
        return ItemTypeCatalog(items=workspace.layout.item_types())

    @router.post("/item-types", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_item_type(workspace: CurrentWorkspace, request: CreateItemType) -> ItemType:
        return workspace.layout.create_item_type(request)

    @router.put("/item-types/{typeId}", dependencies=[Depends(require_admin)])
    def update_item_type(workspace: CurrentWorkspace, typeId: str, request: SaveItemType) -> ItemType:
        return workspace.layout.update_item_type(typeId, request)

    @router.get("/device-types")
    def list_device_types(workspace: CurrentWorkspace) -> DeviceTypeCatalog:
        return DeviceTypeCatalog(items=workspace.layout.device_types())

    @router.post("/device-types", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_device_type(workspace: CurrentWorkspace, request: CreateDeviceType) -> DeviceType:
        return workspace.layout.create_device_type(request)

    @router.put("/device-types/{typeId}", dependencies=[Depends(require_admin)])
    def update_device_type(workspace: CurrentWorkspace, typeId: str, request: SaveDeviceType) -> DeviceType:
        return workspace.layout.update_device_type(typeId, request)

    return router
