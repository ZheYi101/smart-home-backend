from collections.abc import Callable, Iterable
from itertools import combinations
import json
from math import isfinite
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, field_validator
from pydantic.alias_generators import to_camel
from shapely import LineString, Polygon, box
from shapely.affinity import rotate


class LayoutModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Name = Identifier
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200_000)]
PositiveCm = Annotated[FiniteFloat, Field(gt=0)]
Revision = Annotated[int, Field(ge=0)]


class Point(LayoutModel):
    x_cm: FiniteFloat
    y_cm: FiniteFloat


Boundary = Annotated[list[Point], Field(min_length=3)]


class Room(LayoutModel):
    id: Identifier
    name: Name
    boundary: Boundary


class Wall(LayoutModel):
    id: Identifier
    x1_cm: FiniteFloat
    y1_cm: FiniteFloat
    x2_cm: FiniteFloat
    y2_cm: FiniteFloat
    thickness_cm: PositiveCm
    height_cm: PositiveCm


class Item(LayoutModel):
    id: Identifier
    furniture_type_id: Identifier
    name: Name
    x_cm: FiniteFloat
    y_cm: FiniteFloat
    z_cm: FiniteFloat | None = None
    rotation_deg: Annotated[FiniteFloat, Field(ge=0, lt=360)] = 0
    width_cm: PositiveCm
    depth_cm: PositiveCm
    height_cm: PositiveCm
    properties: dict = Field(default_factory=dict)
    room_id: Identifier | None = None
    device_id: Identifier | None = None

    @field_validator("properties")
    @classmethod
    def check_properties(cls, value: dict) -> dict:
        json.dumps(value, allow_nan=False)
        return value


class ConfigProperty(LayoutModel):
    key: Identifier
    label: Name
    type: Literal["string", "number", "boolean", "enum", "color"]
    default: Any = None
    unit: str | None = None
    minimum: FiniteFloat | None = None
    maximum: FiniteFloat | None = None
    options: list[str] | None = None


class ConfigSchema(LayoutModel):
    properties: list[ConfigProperty] = Field(default_factory=list)


class FurnitureType(LayoutModel):
    id: Identifier
    name: Name
    category: Identifier
    width_cm: PositiveCm
    depth_cm: PositiveCm
    height_cm: PositiveCm
    icon_ref: NonEmptyText
    image_ref: NonEmptyText
    config_schema: ConfigSchema = Field(default_factory=ConfigSchema)
    device_type_id: Identifier | None


class DeviceCapability(LayoutModel):
    key: Identifier
    value_type: Literal["boolean", "number", "enum"]
    writable: bool = True
    unit: str | None = None
    minimum: FiniteFloat | None = None
    maximum: FiniteFloat | None = None
    options: list[str] | None = None
    default_value: Any


class DeviceType(LayoutModel):
    id: Identifier
    name: Name
    capabilities: list[DeviceCapability]


class DeviceTypeUsage(LayoutModel):
    states: list[dict]
    scene_keys: list[str]


class LayoutContents(LayoutModel):
    rooms: list[Room]
    walls: list[Wall]
    items: list[Item]


class FloorDraft(LayoutContents):
    id: Identifier
    name: Name
    revision: Revision | None = None
    boundary_override: Boundary | None = None
    height_override_cm: PositiveCm | None = None


class FloorLayout(FloorDraft):
    revision: Revision


class FloorView(FloorLayout):
    level: int
    boundary: Boundary
    height_cm: PositiveCm
    elevation_cm: FiniteFloat
    home_revision: Revision


class SaveFloor(LayoutContents):
    revision: Revision
    home_revision: Revision


class MoveItem(LayoutModel):
    revision: Revision
    home_revision: Revision
    x_cm: FiniteFloat
    y_cm: FiniteFloat
    z_cm: FiniteFloat | None = None


class ExportItems(LayoutModel):
    format_version: Literal[1]
    source_floor_id: Identifier
    items: list[Item]


class ImportItems(LayoutModel):
    revision: Revision
    home_revision: Revision
    format_version: Literal[1]
    items: Annotated[list[Item], Field(min_length=1)]


class SaveFurnitureType(LayoutModel):
    name: Name
    category: Identifier
    width_cm: PositiveCm
    depth_cm: PositiveCm
    height_cm: PositiveCm
    icon_ref: NonEmptyText
    image_ref: NonEmptyText
    config_schema: ConfigSchema = Field(default_factory=ConfigSchema)
    device_type_id: Identifier | None = None


class CreateFurnitureType(SaveFurnitureType):
    id: Identifier | None = None


class SaveDeviceType(LayoutModel):
    name: Name
    capabilities: Annotated[list[DeviceCapability], Field(min_length=1)]


class CreateDeviceType(SaveDeviceType):
    id: Identifier | None = None


class CreateHome(LayoutModel):
    name: Name = "我的家"
    width_cm: PositiveCm = 800
    depth_cm: PositiveCm = 600
    boundary: Boundary | None = None
    floor_count: Annotated[int, Field(ge=1, le=100)] = 1
    total_height_cm: PositiveCm | None = None


class SaveHome(LayoutModel):
    name: Name
    revision: Revision
    boundary: Boundary
    default_floor_height_cm: PositiveCm
    target_total_height_cm: PositiveCm | None = None
    floors: Annotated[list[FloorDraft], Field(min_length=1, max_length=100)]


class HomeLayout(LayoutModel):
    id: Identifier
    name: Name
    revision: Revision
    boundary: Boundary
    default_floor_height_cm: PositiveCm
    floors: list[FloorLayout]


class HomeView(HomeLayout):
    width_cm: PositiveCm
    depth_cm: PositiveCm
    total_height_cm: PositiveCm
    floors: list[FloorView]


class LayoutError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details


class LayoutRepository(Protocol):
    def read(self) -> HomeLayout | None: ...

    def update(self, change: Callable[[HomeLayout | None], HomeLayout]) -> HomeLayout: ...

    def furniture_types(self) -> list[FurnitureType]: ...

    def furniture_type(self, type_id: str) -> FurnitureType | None: ...

    def save_furniture_type(self, furniture_type: FurnitureType) -> None: ...

    def device_types(self) -> list[DeviceType]: ...

    def device_type(self, type_id: str) -> DeviceType | None: ...

    def device_type_usage(self, type_id: str) -> DeviceTypeUsage: ...

    def save_device_type(self, device_type: DeviceType) -> None: ...

    def item_exists(self, item_id: str) -> bool: ...


def require_home(home: HomeLayout | None) -> HomeLayout:
    if home is None:
        raise LayoutError("HOME_NOT_FOUND", "请先创建房屋", 404)
    return home


def find_floor(home: HomeLayout, floor_id: str) -> FloorLayout:
    floor = next((floor for floor in home.floors if floor.id == floor_id), None)
    if floor is None:
        raise LayoutError("FLOOR_NOT_FOUND", "楼层不存在", 404, floorId=floor_id)
    return floor


def check_revision(received: int | None, actual: int, **details: object) -> None:
    if received != actual:
        raise LayoutError("REVISION_CONFLICT", "布局已被更新", 409, currentRevision=actual, **details)


def floor_height(floor: FloorDraft, default_height: float) -> float:
    return default_height if floor.height_override_cm is None else floor.height_override_cm


def boundary_polygon(boundary: Boundary, **details: object) -> Polygon:
    polygon = Polygon([(point.x_cm, point.y_cm) for point in boundary])
    min_x, min_y, max_x, max_y = polygon.bounds
    if (not polygon.is_valid or not isfinite(polygon.area) or polygon.area <= 0
            or not isfinite(max_x - min_x) or not isfinite(max_y - min_y)):
        raise LayoutError("INVALID_BOUNDARY", "轮廓须是面积大于零且无自交的多边形", **details)
    return polygon


def require_unique(ids: Iterable[str], kind: str) -> None:
    seen: set[str] = set()
    for identifier in ids:
        if identifier in seen:
            raise LayoutError("DUPLICATE_ID", "同类对象不能重复使用同一标识", entity=kind, id=identifier)
        seen.add(identifier)


def check_config_schema(schema: ConfigSchema) -> None:
    keys = [prop.key for prop in schema.properties]
    if len(keys) != len(set(keys)):
        raise LayoutError("DUPLICATE_CONFIG_KEY", "家具属性键不能重复")
    for prop in schema.properties:
        details = {"key": prop.key}
        if prop.type == "enum":
            if not prop.options:
                raise LayoutError("INVALID_CONFIG_SCHEMA", "枚举属性必须提供选项", **details)
            if len(prop.options) != len(set(prop.options)):
                raise LayoutError("INVALID_CONFIG_SCHEMA", "枚举选项不能重复", **details)
            if prop.default is not None and prop.default not in prop.options:
                raise LayoutError("INVALID_CONFIG_SCHEMA", "枚举默认值必须属于选项", **details)
        elif prop.type == "number":
            if prop.default is not None and (isinstance(prop.default, bool)
                                             or not isinstance(prop.default, (int, float))):
                raise LayoutError("INVALID_CONFIG_SCHEMA", "数值默认值必须是数字", **details)
            if prop.minimum is not None and prop.maximum is not None and prop.minimum > prop.maximum:
                raise LayoutError("INVALID_CONFIG_SCHEMA", "数值范围最小值不能大于最大值", **details)
            if (prop.default is not None
                    and ((prop.minimum is not None and prop.default < prop.minimum)
                         or (prop.maximum is not None and prop.default > prop.maximum))):
                raise LayoutError("INVALID_CONFIG_SCHEMA", "数值默认值超出范围", **details)
        elif prop.type == "boolean":
            if prop.default is not None and not isinstance(prop.default, bool):
                raise LayoutError("INVALID_CONFIG_SCHEMA", "布尔默认值必须是 true 或 false", **details)
        elif prop.default is not None and not isinstance(prop.default, str):
            raise LayoutError("INVALID_CONFIG_SCHEMA", "文本默认值必须是字符串", **details)


def check_device_capabilities(capabilities: list[DeviceCapability]) -> None:
    keys = [capability.key for capability in capabilities]
    if len(keys) != len(set(keys)):
        raise LayoutError("DUPLICATE_CAPABILITY", "设备能力键不能重复")
    for capability in capabilities:
        details = {"capability": capability.key}
        if capability.value_type == "boolean":
            if not isinstance(capability.default_value, bool):
                raise LayoutError("INVALID_CAPABILITY", "布尔能力默认值必须是 true 或 false", **details)
            if capability.minimum is not None or capability.maximum is not None or capability.options:
                raise LayoutError("INVALID_CAPABILITY", "布尔能力不能配置范围或选项", **details)
        elif capability.value_type == "number":
            if (isinstance(capability.default_value, bool)
                    or not isinstance(capability.default_value, (int, float))):
                raise LayoutError("INVALID_CAPABILITY", "数值能力默认值必须是数字", **details)
            if (capability.minimum is not None and capability.maximum is not None
                    and capability.minimum > capability.maximum):
                raise LayoutError("INVALID_CAPABILITY", "数值能力范围最小值不能大于最大值", **details)
            if capability.options:
                raise LayoutError("INVALID_CAPABILITY", "数值能力不能配置选项", **details)
            if ((capability.minimum is not None and capability.default_value < capability.minimum)
                    or (capability.maximum is not None and capability.default_value > capability.maximum)):
                raise LayoutError("INVALID_CAPABILITY", "数值能力默认值超出范围", **details)
        else:
            if not capability.options:
                raise LayoutError("INVALID_CAPABILITY", "枚举能力必须提供选项", **details)
            if len(capability.options) != len(set(capability.options)):
                raise LayoutError("INVALID_CAPABILITY", "枚举选项不能重复", **details)
            if capability.default_value not in capability.options:
                raise LayoutError("INVALID_CAPABILITY", "枚举默认值必须属于选项", **details)
            if capability.minimum is not None or capability.maximum is not None:
                raise LayoutError("INVALID_CAPABILITY", "枚举能力不能配置数值范围", **details)


def capability_value_valid(capability: DeviceCapability, value: object) -> bool:
    if capability.value_type == "boolean":
        return isinstance(value, bool)
    if capability.value_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return ((capability.minimum is None or value >= capability.minimum)
                and (capability.maximum is None or value <= capability.maximum))
    return isinstance(value, str) and capability.options is not None and value in capability.options


def check_floor(floor: FloorLayout, boundary: Polygon, height: float) -> FloorLayout:
    require_unique((room.id for room in floor.rooms), "room")
    require_unique((wall.id for wall in floor.walls), "wall")
    require_unique((item.id for item in floor.items), "item")
    rooms = {room.id: boundary_polygon(room.boundary, roomId=room.id, floorId=floor.id) for room in floor.rooms}
    for room_id, polygon in rooms.items():
        if not boundary.covers(polygon):
            raise LayoutError("ROOM_OUTSIDE_FLOOR", "房间轮廓超出楼层", roomId=room_id, floorId=floor.id)
    for (left_id, left), (right_id, right) in combinations(rooms.items(), 2):
        if left.relate_pattern(right, "T********"):
            raise LayoutError("ROOMS_OVERLAP", "同一层的房间内部不能重叠", roomIds=[left_id, right_id])

    for wall in floor.walls:
        line = LineString([(wall.x1_cm, wall.y1_cm), (wall.x2_cm, wall.y2_cm)])
        if line.length == 0 or wall.height_cm > height or not boundary.covers(line):
            raise LayoutError("INVALID_WALL_PLACEMENT", "墙段须有长度且位于本层范围内", wallId=wall.id, floorId=floor.id)

    items: list[Item] = []
    for item in floor.items:
        half_height = item.height_cm / 2
        z_cm = half_height if item.z_cm is None else item.z_cm
        if z_cm < half_height or z_cm + half_height > height:
            raise LayoutError("ITEM_OUTSIDE_FLOOR_HEIGHT", "物品超出本层地面或天花板", itemId=item.id, floorId=floor.id)
        half_width = item.width_cm / 2
        half_depth = item.depth_cm / 2
        footprint = box(item.x_cm - half_width, item.y_cm - half_depth,
                        item.x_cm + half_width, item.y_cm + half_depth)
        footprint = rotate(footprint, item.rotation_deg, origin=(item.x_cm, item.y_cm))
        if not isfinite(footprint.area) or footprint.area <= 0:
            raise LayoutError("INVALID_ITEM_SIZE", "物品占地必须有有效面积", itemId=item.id, floorId=floor.id)
        room_ids = [room_id for room_id, polygon in rooms.items() if polygon.covers(footprint)]
        if len(room_ids) != 1:
            raise LayoutError("ITEM_OUTSIDE_ROOM", "物品必须完整落在同一个房间内", itemId=item.id, floorId=floor.id)
        items.append(item.model_copy(update={"room_id": room_ids[0], "z_cm": z_cm}))
    return floor.model_copy(update={"items": items})


def check_layout(home: HomeLayout) -> HomeLayout:
    outer = boundary_polygon(home.boundary)
    if not isfinite(sum(floor_height(floor, home.default_floor_height_cm) for floor in home.floors)):
        raise LayoutError("INVALID_FLOOR_HEIGHT", "房屋总高超出可计算范围")
    floors = []
    for floor in home.floors:
        boundary = outer if floor.boundary_override is None else boundary_polygon(floor.boundary_override, floorId=floor.id)
        floors.append(check_floor(floor, boundary, floor_height(floor, home.default_floor_height_cm)))
    return home.model_copy(update={"floors": floors})


def view(home: HomeLayout) -> HomeView:
    elevation = 0.0
    floors: list[FloorView] = []
    for level, floor in enumerate(home.floors):
        height = floor_height(floor, home.default_floor_height_cm)
        floors.append(FloorView(**floor.model_dump(), level=level, height_cm=height, elevation_cm=elevation,
                                boundary=floor.boundary_override or home.boundary, home_revision=home.revision))
        elevation += height
    x_values = [point.x_cm for point in home.boundary]
    y_values = [point.y_cm for point in home.boundary]
    return HomeView(**home.model_dump(exclude={"floors"}), floors=floors, total_height_cm=elevation,
                    width_cm=max(x_values) - min(x_values), depth_cm=max(y_values) - min(y_values))


class ManageLayout:
    def __init__(self, repository: LayoutRepository) -> None:
        self._repository = repository

    def read(self) -> HomeView:
        return view(require_home(self._repository.read()))

    def floors(self) -> list[FloorView]:
        home = self._repository.read()
        return [] if home is None else view(home).floors

    def floor(self, floor_id: str) -> FloorView:
        return self._floor_view(self.read(), floor_id)

    def furniture_types(self) -> list[FurnitureType]:
        return self._repository.furniture_types()

    def device_types(self) -> list[DeviceType]:
        return self._repository.device_types()

    def create_furniture_type(self, request: CreateFurnitureType) -> FurnitureType:
        check_config_schema(request.config_schema)
        type_id = request.id or f"custom.{uuid4().hex[:12]}"
        if self._repository.furniture_type(type_id) is not None:
            raise LayoutError("FURNITURE_TYPE_EXISTS", "家具模板标识已存在", 409, typeId=type_id)
        furniture_type = FurnitureType(id=type_id, **request.model_dump(exclude={"id"}))
        self._repository.save_furniture_type(furniture_type)
        return furniture_type

    def update_furniture_type(self, type_id: str, request: SaveFurnitureType) -> FurnitureType:
        check_config_schema(request.config_schema)
        if self._repository.furniture_type(type_id) is None:
            raise LayoutError("FURNITURE_TYPE_NOT_FOUND", "家具模板不存在", 404, typeId=type_id)
        furniture_type = FurnitureType(id=type_id, **request.model_dump())
        self._repository.save_furniture_type(furniture_type)
        return furniture_type

    def create_device_type(self, request: CreateDeviceType) -> DeviceType:
        check_device_capabilities(request.capabilities)
        type_id = request.id or f"custom.{uuid4().hex[:12]}"
        if self._repository.device_type(type_id) is not None:
            raise LayoutError("DEVICE_TYPE_EXISTS", "设备类型标识已存在", 409, typeId=type_id)
        device_type = DeviceType(id=type_id, **request.model_dump(exclude={"id"}))
        self._repository.save_device_type(device_type)
        return device_type

    def update_device_type(self, type_id: str, request: SaveDeviceType) -> DeviceType:
        check_device_capabilities(request.capabilities)
        existing = self._repository.device_type(type_id)
        if existing is None:
            raise LayoutError("DEVICE_TYPE_NOT_FOUND", "设备类型不存在", 404, typeId=type_id)
        usage = self._repository.device_type_usage(type_id)
        old_by_key = {capability.key: capability for capability in existing.capabilities}
        new_by_key = {capability.key: capability for capability in request.capabilities}
        for key, previous in old_by_key.items():
            if key not in new_by_key:
                if key in usage.scene_keys or any(key in state for state in usage.states):
                    raise LayoutError("CAPABILITY_IN_USE", "设备能力正在被设备或场景使用，不能删除",
                                      409, capability=key)
            elif previous.value_type != new_by_key[key].value_type:
                if any(key in state for state in usage.states):
                    raise LayoutError("CAPABILITY_TYPE_CONFLICT", "已有设备使用该能力，不能修改值类型",
                                      409, capability=key)
        for state in usage.states:
            for key, value in state.items():
                capability = new_by_key.get(key)
                if capability is not None and not capability_value_valid(capability, value):
                    raise LayoutError("CAPABILITY_VALUE_CONFLICT", "已有设备的当前值不符合新范围",
                                      409, capability=key)
        device_type = DeviceType(id=type_id, **request.model_dump())
        self._repository.save_device_type(device_type)
        return device_type

    def create(self, request: CreateHome) -> HomeView:
        def change(current: HomeLayout | None) -> HomeLayout:
            if current is not None:
                raise LayoutError("HOME_EXISTS", "已创建房屋", 409)
            boundary = request.boundary or [Point(x_cm=x, y_cm=y) for x, y in (
                (0, 0), (request.width_cm, 0), (request.width_cm, request.depth_cm), (0, request.depth_cm),
            )]
            height = 280.0 if request.total_height_cm is None else request.total_height_cm / request.floor_count
            if height <= 0:
                raise LayoutError("INVALID_FLOOR_HEIGHT", "层高必须为正")
            floors = [FloorLayout(id=uuid4().hex, name=f"{level + 1} 层", revision=0, rooms=[], walls=[], items=[])
                      for level in range(request.floor_count)]
            return check_layout(HomeLayout(id="home", name=request.name, revision=0, boundary=boundary,
                                           default_floor_height_cm=height, floors=floors))

        return view(self._repository.update(change))

    def save(self, request: SaveHome) -> HomeView:
        def change(current: HomeLayout | None) -> HomeLayout:
            home = require_home(current)
            check_revision(request.revision, home.revision, entity="home")
            require_unique((floor.id for floor in request.floors), "floor")
            if [floor.id for floor in request.floors[:len(home.floors)]] != [floor.id for floor in home.floors]:
                raise LayoutError("INVALID_FLOOR_ORDER", "现有楼层保留原有顺序，新楼层添加在末尾")

            default_height = request.default_floor_height_cm
            delta = 0.0
            if request.target_total_height_cm is not None:
                current_total = sum(floor_height(floor, default_height) for floor in request.floors)
                if not isfinite(current_total):
                    raise LayoutError("INVALID_FLOOR_HEIGHT", "房屋总高超出可计算范围")
                delta = (request.target_total_height_cm - current_total) / len(request.floors)
            if default_height + delta <= 0:
                raise LayoutError("INVALID_FLOOR_HEIGHT", "分摊后默认层高必须为正")

            floors: list[FloorLayout] = []
            for index, draft in enumerate(request.floors):
                revision = 0
                if index < len(home.floors):
                    previous = home.floors[index]
                    check_revision(draft.revision, previous.revision, floorId=previous.id)
                    revision = previous.revision + 1
                override = None if draft.height_override_cm is None else draft.height_override_cm + delta
                if override is not None and override <= 0:
                    raise LayoutError("INVALID_FLOOR_HEIGHT", "分摊后各层层高必须为正", floorId=draft.id)
                floors.append(FloorLayout(**draft.model_dump(exclude={"revision", "height_override_cm"}),
                                          revision=revision, height_override_cm=override))
            return check_layout(HomeLayout(id=home.id, revision=home.revision + 1, name=request.name,
                                           boundary=request.boundary, default_floor_height_cm=default_height + delta,
                                           floors=floors))

        return view(self._repository.update(change))

    def save_floor(self, floor_id: str, request: SaveFloor) -> FloorView:
        contents = {"rooms": request.rooms, "walls": request.walls, "items": request.items}
        return self._edit_floor(floor_id, request.home_revision, request.revision,
                                lambda floor: floor.model_copy(update=contents))

    def move_item(self, floor_id: str, item_id: str, request: MoveItem) -> FloorView:
        def move(floor: FloorLayout) -> FloorLayout:
            item = next((item for item in floor.items if item.id == item_id), None)
            if item is None:
                raise LayoutError("ITEM_NOT_FOUND", "物品不存在", 404, itemId=item_id)
            position = {"x_cm": request.x_cm, "y_cm": request.y_cm}
            if request.z_cm is not None:
                position["z_cm"] = request.z_cm
            items = [item.model_copy(update=position) if value.id == item_id else value for value in floor.items]
            return floor.model_copy(update={"items": items})

        return self._edit_floor(floor_id, request.home_revision, request.revision, move)

    def export_items(self, floor_id: str) -> ExportItems:
        floor = self.floor(floor_id)
        return ExportItems(
            format_version=1,
            source_floor_id=floor_id,
            items=[item.model_copy(update={"device_id": None}) for item in floor.items],
        )

    def import_items(self, floor_id: str, request: ImportItems) -> FloorView:
        require_unique((item.id for item in request.items), "item")
        for item in request.items:
            if self._repository.item_exists(item.id):
                raise LayoutError("ITEM_ID_CONFLICT", "导入物品标识已存在", 409, itemId=item.id)

        def append(floor: FloorLayout) -> FloorLayout:
            existing = {item.id for item in floor.items}
            for item in request.items:
                if item.id in existing:
                    raise LayoutError("ITEM_ID_CONFLICT", "导入物品标识已存在", 409, itemId=item.id)
            imported = [item.model_copy(update={"device_id": None, "room_id": None})
                        for item in request.items]
            return floor.model_copy(update={"items": [*floor.items, *imported]})

        return self._edit_floor(floor_id, request.home_revision, request.revision, append)

    def _edit_floor(self, floor_id: str, home_revision: int, revision: int,
                    edit: Callable[[FloorLayout], FloorLayout]) -> FloorView:
        def change(current: HomeLayout | None) -> HomeLayout:
            home = require_home(current)
            check_revision(home_revision, home.revision, entity="home")
            floor = find_floor(home, floor_id)
            check_revision(revision, floor.revision, floorId=floor_id)
            boundary = boundary_polygon(floor.boundary_override or home.boundary, floorId=floor_id)
            updated = check_floor(edit(floor), boundary, floor_height(floor, home.default_floor_height_cm))
            updated = updated.model_copy(update={"revision": revision + 1})
            return home.model_copy(update={"floors": [updated if old.id == floor_id else old for old in home.floors]})

        return self._floor_view(view(self._repository.update(change)), floor_id)

    @staticmethod
    def _floor_view(home: HomeView, floor_id: str) -> FloorView:
        floor = next((floor for floor in home.floors if floor.id == floor_id), None)
        if floor is None:
            raise LayoutError("FLOOR_NOT_FOUND", "楼层不存在", 404, floorId=floor_id)
        return floor
