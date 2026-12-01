from fastapi import APIRouter, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.application.layout import (
    CreateHome,
    FloorView,
    FurnitureType,
    HomeView,
    LayoutError,
    LayoutModel,
    ManageLayout,
    MoveItem,
    SaveFloor,
    SaveHome,
)


class FloorList(LayoutModel):
    items: list[FloorView]


class FurnitureCatalog(LayoutModel):
    items: list[FurnitureType]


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

    @router.post("/home", status_code=status.HTTP_201_CREATED)
    def create_home(request: CreateHome) -> HomeView:
        return layout.create(request)

    @router.put("/home")
    def save_home(request: SaveHome) -> HomeView:
        return layout.save(request)

    @router.get("/floors")
    def list_floors() -> FloorList:
        return FloorList(items=layout.floors())

    @router.get("/floors/{floorId}/layout")
    def read_floor(floorId: str) -> FloorView:
        return layout.floor(floorId)

    @router.put("/floors/{floorId}/layout")
    def save_floor(floorId: str, request: SaveFloor) -> FloorView:
        return layout.save_floor(floorId, request)

    @router.patch("/floors/{floorId}/layout/items/{itemId}")
    def move_item(floorId: str, itemId: str, request: MoveItem) -> FloorView:
        return layout.move_item(floorId, itemId, request)

    @router.get("/furniture-types")
    def list_furniture_types() -> FurnitureCatalog:
        return FurnitureCatalog(items=layout.furniture_types())

    return router
