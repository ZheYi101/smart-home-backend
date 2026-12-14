from fastapi import Depends, APIRouter, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.auth import require_admin
from app.application.layout import (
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
    ManageLayout,
    MoveItem,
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


def build_layout_router(layout: ManageLayout) -> APIRouter:
    router = APIRouter(tags=["户型"])

    @router.get("/home")
    def read_home() -> HomeView:
        return layout.read()

    @router.post("/home", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_home(request: CreateHome) -> HomeView:
        return layout.create(request)

    @router.put("/home", dependencies=[Depends(require_admin)])
    def save_home(request: SaveHome) -> HomeView:
        return layout.save(request)

    @router.get("/floors")
    def list_floors() -> FloorList:
        return FloorList(items=layout.floors())

    @router.get("/floors/{floorId}/layout")
    def read_floor(floorId: str) -> FloorView:
        return layout.floor(floorId)

    @router.put("/floors/{floorId}/layout", dependencies=[Depends(require_admin)])
    def save_floor(floorId: str, request: SaveFloor) -> FloorView:
        return layout.save_floor(floorId, request)

    @router.patch("/floors/{floorId}/layout/items/{itemId}", dependencies=[Depends(require_admin)])
    def move_item(floorId: str, itemId: str, request: MoveItem) -> FloorView:
        return layout.move_item(floorId, itemId, request)

    @router.get("/floors/{floorId}/items/export")
    def export_items(floorId: str) -> ExportItems:
        return layout.export_items(floorId)

    @router.post("/floors/{floorId}/items/import", dependencies=[Depends(require_admin)])
    def import_items(floorId: str, request: ImportItems) -> FloorView:
        return layout.import_items(floorId, request)

    @router.get("/item-types")
    def list_item_types() -> ItemTypeCatalog:
        return ItemTypeCatalog(items=layout.item_types())

    @router.post("/item-types", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_item_type(request: CreateItemType) -> ItemType:
        return layout.create_item_type(request)

    @router.put("/item-types/{typeId}", dependencies=[Depends(require_admin)])
    def update_item_type(typeId: str, request: SaveItemType) -> ItemType:
        return layout.update_item_type(typeId, request)

    @router.get("/device-types")
    def list_device_types() -> DeviceTypeCatalog:
        return DeviceTypeCatalog(items=layout.device_types())

    @router.post("/device-types", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin)])
    def create_device_type(request: CreateDeviceType) -> DeviceType:
        return layout.create_device_type(request)

    @router.put("/device-types/{typeId}", dependencies=[Depends(require_admin)])
    def update_device_type(typeId: str, request: SaveDeviceType) -> DeviceType:
        return layout.update_device_type(typeId, request)

    return router
