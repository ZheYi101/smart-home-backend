from collections.abc import Callable, Iterable
from itertools import combinations
import json
import re
from math import atan2, degrees, hypot, isfinite
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, field_validator
from pydantic.alias_generators import to_camel
from shapely import LineString, Point as ShapelyPoint, Polygon, box
from shapely.affinity import rotate

SCHEMA_VERSION = 1
COORDINATE_SYSTEM_VERSION = 1
EPSILON = 1e-6


class LayoutModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Name = Identifier
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200_000)]
PositiveCm = Annotated[FiniteFloat, Field(gt=0)]
NonNegativeCm = Annotated[FiniteFloat, Field(ge=0)]
Revision = Annotated[int, Field(ge=0)]

ElementKind = Literal["item", "doorway", "window"]
AnchorType = Literal["floor", "wall", "ceiling"]


class Point(LayoutModel):
    x_cm: FiniteFloat
    y_cm: FiniteFloat


class CoordinateSystem(LayoutModel):
    origin: Literal["home"] = "home"
    x_axis: Literal["right"] = "right"
    y_axis: Literal["down"] = "down"
    z_axis: Literal["up"] = "up"


Boundary = Annotated[list[Point], Field(min_length=3)]


class Room(LayoutModel):
    id: Identifier
    name: Name
    room_type: Identifier = "other"
    floor_offset_cm: NonNegativeCm = 0
    ceiling_height_cm: PositiveCm
    vertices: Boundary


class Wall(LayoutModel):
    id: Identifier
    start: Point
    end: Point
    thickness_cm: PositiveCm
    height_cm: PositiveCm


class Dimensions(LayoutModel):
    width_cm: PositiveCm
    depth_cm: PositiveCm
    height_cm: PositiveCm


class FloorPosition(LayoutModel):
    x_cm: FiniteFloat
    y_cm: FiniteFloat
    z_cm: FiniteFloat


class WallPosition(LayoutModel):
    offset_cm: FiniteFloat
    z_cm: FiniteFloat


class CeilingPosition(LayoutModel):
    x_cm: FiniteFloat
    y_cm: FiniteFloat
    offset_from_ceiling_cm: NonNegativeCm


Position = FloorPosition | WallPosition | CeilingPosition


class Item(LayoutModel):
    id: Identifier
    element_kind: Literal["item"] = "item"
    item_type_id: Identifier
    name: Name
    properties: dict = Field(default_factory=dict)
    anchor_type: AnchorType
    room_id: Identifier
    wall_id: Identifier | None = None
    dimensions: Dimensions
    position: Position
    rotation_deg: Annotated[FiniteFloat, Field(ge=0, lt=360)] = 0
    device_id: Identifier | None = None

    @field_validator("properties")
    @classmethod
    def check_properties(cls, value: dict) -> dict:
        json.dumps(value, allow_nan=False)
        return value


class DoorSwing(LayoutModel):
    """门扇开启方向：开向哪个房间，以及铰链在哪一侧门框。"""

    room_id: Identifier | None = None
    hinge: Literal["start", "end"] = "start"


class Doorway(LayoutModel):
    id: Identifier
    element_kind: Literal["doorway"] = "doorway"
    item_type_id: Identifier
    name: Name
    properties: dict = Field(default_factory=dict)
    wall_id: Identifier
    room_ids: Annotated[list[Identifier], Field(min_length=2, max_length=2)]
    offset_cm: FiniteFloat
    width_cm: PositiveCm
    bottom_cm: NonNegativeCm = 0
    height_cm: PositiveCm
    swing: DoorSwing | None = None
    device_id: Identifier | None = None

    @field_validator("properties")
    @classmethod
    def check_properties(cls, value: dict) -> dict:
        json.dumps(value, allow_nan=False)
        return value


class Window(LayoutModel):
    id: Identifier
    element_kind: Literal["window"] = "window"
    item_type_id: Identifier
    name: Name
    properties: dict = Field(default_factory=dict)
    wall_id: Identifier
    room_id: Identifier | None = None
    offset_cm: FiniteFloat
    width_cm: PositiveCm
    bottom_cm: NonNegativeCm = 0
    height_cm: PositiveCm
    device_id: Identifier | None = None

    @field_validator("properties")
    @classmethod
    def check_properties(cls, value: dict) -> dict:
        json.dumps(value, allow_nan=False)
        return value


LayoutElement = Item | Doorway | Window


class SnapshotRoom(LayoutModel):
    id: Identifier
    floor_offset_cm: NonNegativeCm = 0
    ceiling_height_cm: PositiveCm
    vertices: Boundary


class SnapshotWall(LayoutModel):
    id: Identifier
    start: Point
    end: Point
    thickness_cm: PositiveCm
    height_cm: PositiveCm


class SnapshotDoorway(LayoutModel):
    id: Identifier
    wall_id: Identifier
    room_ids: Annotated[list[Identifier], Field(min_length=2, max_length=2)]
    offset_cm: FiniteFloat
    width_cm: PositiveCm
    bottom_cm: NonNegativeCm = 0
    height_cm: PositiveCm
    swing: DoorSwing | None = None


class SnapshotWindow(LayoutModel):
    id: Identifier
    wall_id: Identifier
    room_id: Identifier | None = None
    offset_cm: FiniteFloat
    width_cm: PositiveCm
    bottom_cm: NonNegativeCm = 0
    height_cm: PositiveCm


class SnapshotItem(LayoutModel):
    id: Identifier
    anchor_type: AnchorType
    room_id: Identifier
    wall_id: Identifier | None = None
    dimensions: Dimensions
    position: Position
    rotation_deg: Annotated[FiniteFloat, Field(ge=0, lt=360)] = 0


class SnapshotFloor(LayoutModel):
    id: Identifier
    level: int
    elevation_cm: FiniteFloat
    height_cm: PositiveCm
    boundary: Boundary | None = None
    rooms: list[SnapshotRoom] = Field(default_factory=list)
    walls: list[SnapshotWall] = Field(default_factory=list)
    doorways: list[SnapshotDoorway] = Field(default_factory=list)
    windows: list[SnapshotWindow] = Field(default_factory=list)
    items: list[SnapshotItem] = Field(default_factory=list)


class SnapshotHome(LayoutModel):
    schema_version: int
    coordinate_system_version: int
    unit: Literal["cm"] = "cm"
    coordinate_system: CoordinateSystem = Field(default_factory=CoordinateSystem)
    boundary: Boundary
    default_floor_height_cm: PositiveCm
    floors: list[SnapshotFloor] = Field(default_factory=list)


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


class ItemType(LayoutModel):
    id: Identifier
    element_kind: ElementKind
    name: Name
    category: Identifier
    width_cm: PositiveCm
    depth_cm: PositiveCm
    height_cm: PositiveCm
    icon_ref: NonEmptyText
    image_ref: NonEmptyText
    default_anchor_type: AnchorType = "floor"
    config_schema: ConfigSchema = Field(default_factory=ConfigSchema)
    render_key: NonEmptyText
    device_type_id: Identifier | None = None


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
    rooms: list[Room] = Field(default_factory=list)
    walls: list[Wall] = Field(default_factory=list)
    doorways: list[Doorway] = Field(default_factory=list)
    windows: list[Window] = Field(default_factory=list)
    items: list[Item] = Field(default_factory=list)


class FloorDraft(LayoutContents):
    id: Identifier
    name: Name
    revision: Revision | None = None
    boundary: Boundary | None = None
    height_cm: PositiveCm | None = None


class FloorLayout(FloorDraft):
    revision: Revision
    level: int
    elevation_cm: FiniteFloat
    height_cm: PositiveCm


class FloorView(FloorLayout):
    boundary: Boundary
    home_revision: Revision


class SaveFloor(LayoutContents):
    revision: Revision
    home_revision: Revision


class MoveItem(LayoutModel):
    revision: Revision
    home_revision: Revision
    position: Position
    room_id: Identifier | None = None
    wall_id: Identifier | None = None


class ExportItems(LayoutModel):
    format_version: Literal[2]
    source_floor_id: Identifier
    items: list[Item]


class ImportItems(LayoutModel):
    revision: Revision
    home_revision: Revision
    format_version: Literal[2]
    items: Annotated[list[Item], Field(min_length=1)]


class SaveItemType(LayoutModel):
    element_kind: ElementKind
    name: Name
    category: Identifier
    width_cm: PositiveCm
    depth_cm: PositiveCm
    height_cm: PositiveCm
    icon_ref: NonEmptyText
    image_ref: NonEmptyText
    default_anchor_type: AnchorType = "floor"
    config_schema: ConfigSchema = Field(default_factory=ConfigSchema)
    render_key: NonEmptyText
    device_type_id: Identifier | None = None


class CreateItemType(SaveItemType):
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


class PreviewArchive(LayoutModel):
    revision: Revision
    removed_floor_ids: list[Identifier] = Field(min_length=1, max_length=99)


class ArchiveImpact(LayoutModel):
    token: str
    floor_names: list[str]
    room_count: int
    element_count: int
    device_count: int
    session_count: int
    scene_names: list[str]
    action_count: int


class SaveHome(LayoutModel):
    removed_floor_ids: list[Identifier] = Field(default_factory=list, max_length=99)
    archive_token: str | None = Field(default=None, max_length=64)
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
    schema_version: int = SCHEMA_VERSION
    coordinate_system_version: int = COORDINATE_SYSTEM_VERSION
    unit: Literal["cm"] = "cm"
    coordinate_system: CoordinateSystem = Field(default_factory=CoordinateSystem)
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

    def preview_archive(self, request: PreviewArchive) -> ArchiveImpact: ...

    def update(self, change: Callable[[HomeLayout | None], HomeLayout],
               *, archive_token: str | None = None) -> HomeLayout: ...

    def item_types(self) -> list[ItemType]: ...

    def item_type(self, type_id: str) -> ItemType | None: ...

    def save_item_type(self, item_type: ItemType) -> None: ...

    def device_types(self) -> list[DeviceType]: ...

    def device_type(self, type_id: str) -> DeviceType | None: ...

    def device_type_usage(self, type_id: str) -> DeviceTypeUsage: ...

    def save_device_type(self, device_type: DeviceType) -> None: ...

    def element_exists(self, element_id: str) -> bool: ...

    def item_locations(self) -> dict[str, tuple[str, str | None]]: ...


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
        raise LayoutError("DUPLICATE_CONFIG_KEY", "物品属性键不能重复")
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
        elif prop.type == "color" and prop.default is not None:
            if not _valid_color(prop.default):
                raise LayoutError("INVALID_CONFIG_SCHEMA", "颜色默认值须为六位十六进制色值", **details)
        elif prop.default is not None and not isinstance(prop.default, str):
            raise LayoutError("INVALID_CONFIG_SCHEMA", "文本默认值必须是字符串", **details)


def _valid_color(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None


def check_instance_properties(schema: ConfigSchema, values: dict, element_id: str) -> None:
    """实例可省略属性使用模板默认值，显式设置的每个值必须符合模板。"""
    fields = {prop.key: prop for prop in schema.properties}
    for key, value in values.items():
        field = fields.get(key)
        details = {"elementId": element_id, "key": key}
        if field is None:
            raise LayoutError("UNKNOWN_PROPERTY", f"模板中没有属性“{key}”", **details)
        if field.type == "number":
            valid = (type(value) in (int, float)
                     and (field.minimum is None or value >= field.minimum)
                     and (field.maximum is None or value <= field.maximum))
        elif field.type == "enum":
            valid = value in (field.options or [])
        elif field.type == "boolean":
            valid = isinstance(value, bool)
        elif field.type == "color":
            valid = _valid_color(value)
        else:
            valid = isinstance(value, str)
        if not valid:
            raise LayoutError("INVALID_PROPERTY", f"“{field.label}”的类型或取值不符合模板", **details)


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


def check_item_type(item_type: ItemType) -> None:
    if item_type.element_kind in ("doorway", "window") and item_type.default_anchor_type != "wall":
        raise LayoutError("INVALID_ANCHOR", "门窗模板的默认安装方式必须是墙面",
                          typeId=item_type.id)


def _wall_frame(wall: Wall) -> tuple[float, float, float]:
    dx = wall.end.x_cm - wall.start.x_cm
    dy = wall.end.y_cm - wall.start.y_cm
    length = hypot(dx, dy)
    if length <= EPSILON:
        raise LayoutError("INVALID_WALL", "墙段长度必须大于零", wallId=wall.id)
    return dx, dy, length


def _point_on_wall(wall: Wall, offset: float) -> tuple[float, float]:
    dx, dy, length = _wall_frame(wall)
    return wall.start.x_cm + dx / length * offset, wall.start.y_cm + dy / length * offset


def _adjacent_sides(wall: Wall, offset: float, width: float, room: Polygon) -> set[int]:
    """沿开口全宽检查墙的两个侧面，兼容凹形房间与任意墙体方向。"""
    dx, dy, length = _wall_frame(wall)
    endpoints = [_point_on_wall(wall, offset + sign * width / 2) for sign in (-1, 1)]
    sides = set()
    for sign in (-1, 1):
        scale = sign * wall.thickness_cm / (2 * length)
        face = LineString([(x - dy * scale, y + dx * scale) for x, y in endpoints])
        if room.covers(face):
            sides.add(sign)
    return sides


def _item_footprint(
    center_x: float,
    center_y: float,
    dimensions: Dimensions,
    rotation_deg: float,
) -> Polygon:
    half_width = dimensions.width_cm / 2
    half_depth = dimensions.depth_cm / 2
    footprint = box(center_x - half_width, center_y - half_depth,
                    center_x + half_width, center_y + half_depth)
    return rotate(footprint, rotation_deg, origin=(center_x, center_y))


def _wall_item_footprint(
    wall: Wall,
    room_polygon: Polygon,
    item: Item,
) -> Polygon:
    assert isinstance(item.position, WallPosition)
    dx, dy, length = _wall_frame(wall)
    point_x, point_y = _point_on_wall(wall, item.position.offset_cm)
    normal_x, normal_y = -dy / length, dx / length
    probe_distance = wall.thickness_cm / 2 + 1.0
    inward: tuple[float, float] | None = None
    for sign in (1.0, -1.0):
        probe = ShapelyPoint(point_x + sign * normal_x * probe_distance,
                             point_y + sign * normal_y * probe_distance)
        if room_polygon.covers(probe):
            inward = (sign * normal_x, sign * normal_y)
            break
    if inward is None:
        raise LayoutError("WALL_ITEM_OUTSIDE_ROOM", "墙面物品必须位于所属房间一侧",
                          itemId=item.id, wallId=wall.id, roomId=item.room_id)
    depth = item.dimensions.depth_cm
    inset = wall.thickness_cm / 2 + depth / 2
    center_x = point_x + inward[0] * inset
    center_y = point_y + inward[1] * inset
    footprint = box(center_x - item.dimensions.width_cm / 2, center_y - depth / 2,
                    center_x + item.dimensions.width_cm / 2, center_y + depth / 2)
    return rotate(footprint, degrees(atan2(dy, dx)), origin=(center_x, center_y))


def _check_item_vertical(item: Item, room: Room) -> None:
    position = item.position
    if isinstance(position, CeilingPosition):
        half_height = item.dimensions.height_cm / 2
        if position.offset_from_ceiling_cm < half_height - EPSILON:
            raise LayoutError("ITEM_OUTSIDE_ROOM_HEIGHT", "吊顶物品不能穿过天花板",
                              itemId=item.id, roomId=room.id)
        if position.offset_from_ceiling_cm + half_height > room.ceiling_height_cm + EPSILON:
            raise LayoutError("ITEM_OUTSIDE_ROOM_HEIGHT", "吊顶物品低于房间地面",
                              itemId=item.id, roomId=room.id)
        return
    assert isinstance(position, (FloorPosition, WallPosition))
    half_height = item.dimensions.height_cm / 2
    if position.z_cm - half_height < -EPSILON:
        raise LayoutError("ITEM_OUTSIDE_ROOM_HEIGHT", "物品低于房间地面",
                          itemId=item.id, roomId=room.id)
    if position.z_cm + half_height > room.ceiling_height_cm + EPSILON:
        raise LayoutError("ITEM_OUTSIDE_ROOM_HEIGHT", "物品高出房间净高",
                          itemId=item.id, roomId=room.id)


def _check_item(
    item: Item,
    rooms: dict[str, Polygon],
    room_records: dict[str, Room],
    walls: dict[str, Wall],
) -> None:
    room_polygon = rooms.get(item.room_id)
    room = room_records.get(item.room_id)
    if room_polygon is None or room is None:
        raise LayoutError("UNKNOWN_ROOM", "物品所属房间不存在", itemId=item.id, roomId=item.room_id)

    if item.anchor_type == "floor":
        if not isinstance(item.position, FloorPosition) or item.wall_id is not None:
            raise LayoutError("INVALID_ANCHOR", "地面物品必须使用地面位置",
                              itemId=item.id, anchorType=item.anchor_type)
        footprint = _item_footprint(item.position.x_cm, item.position.y_cm,
                                    item.dimensions, item.rotation_deg)
    elif item.anchor_type == "wall":
        if not isinstance(item.position, WallPosition):
            raise LayoutError("INVALID_ANCHOR", "墙面物品必须使用沿墙偏移位置",
                              itemId=item.id, anchorType=item.anchor_type)
        wall = walls.get(item.wall_id) if item.wall_id is not None else None
        if wall is None:
            raise LayoutError("UNKNOWN_WALL", "墙面物品引用的墙体不存在",
                              itemId=item.id, wallId=item.wall_id)
        if abs(item.rotation_deg) > EPSILON:
            raise LayoutError("WALL_ITEM_ROTATION", "墙面物品的朝向由墙体决定，旋转角必须为 0",
                              itemId=item.id)
        _, _, length = _wall_frame(wall)
        if (item.position.offset_cm - item.dimensions.width_cm / 2 < -EPSILON
                or item.position.offset_cm + item.dimensions.width_cm / 2 > length + EPSILON):
            raise LayoutError("WALL_ITEM_OUTSIDE_WALL", "墙面物品超出墙段长度",
                              itemId=item.id, wallId=wall.id)
        top = room.floor_offset_cm + item.position.z_cm + item.dimensions.height_cm / 2
        if top > wall.height_cm + EPSILON:
            raise LayoutError("WALL_ITEM_OUTSIDE_WALL", "墙面物品高出墙顶",
                              itemId=item.id, wallId=wall.id)
        footprint = _wall_item_footprint(wall, room_polygon, item)
    else:
        if not isinstance(item.position, CeilingPosition) or item.wall_id is not None:
            raise LayoutError("INVALID_ANCHOR", "吊顶物品必须使用天花板位置",
                              itemId=item.id, anchorType=item.anchor_type)
        footprint = _item_footprint(item.position.x_cm, item.position.y_cm,
                                    item.dimensions, item.rotation_deg)

    if not isfinite(footprint.area) or footprint.area <= 0:
        raise LayoutError("INVALID_ITEM_SIZE", "物品占地必须有有效面积", itemId=item.id)
    if not room_polygon.covers(footprint):
        raise LayoutError("ITEM_OUTSIDE_ROOM", "物品必须完整落在同一个房间内",
                          itemId=item.id, roomId=item.room_id)
    _check_item_vertical(item, room)


def _check_opening_vertical(opening: Doorway | Window, wall: Wall) -> None:
    if opening.bottom_cm + opening.height_cm > wall.height_cm + EPSILON:
        raise LayoutError("OPENING_OUTSIDE_WALL", "开口高度超出墙体",
                          elementId=opening.id, wallId=wall.id)


def _check_opening_span(opening: Doorway | Window, wall: Wall) -> None:
    _, _, length = _wall_frame(wall)
    if (opening.offset_cm - opening.width_cm / 2 < -EPSILON
            or opening.offset_cm + opening.width_cm / 2 > length + EPSILON):
        raise LayoutError("OPENING_OUTSIDE_WALL", "开口必须完全位于墙段内",
                          elementId=opening.id, wallId=wall.id)


def _check_doorway(
    doorway: Doorway,
    rooms: dict[str, Polygon],
    walls: dict[str, Wall],
) -> None:
    wall = walls.get(doorway.wall_id)
    if wall is None:
        raise LayoutError("UNKNOWN_WALL", "门洞引用的墙体不存在",
                          elementId=doorway.id, wallId=doorway.wall_id)
    _check_opening_span(doorway, wall)
    _check_opening_vertical(doorway, wall)
    sides: list[set[int]] = []
    for room_id in doorway.room_ids:
        room_polygon = rooms.get(room_id)
        if room_polygon is None:
            raise LayoutError("UNKNOWN_ROOM", "门洞两侧房间不存在",
                              elementId=doorway.id, roomId=room_id)
        sides.append(_adjacent_sides(wall, doorway.offset_cm, doorway.width_cm, room_polygon))
    if doorway.room_ids[0] == doorway.room_ids[1] or not any(-side in sides[1] for side in sides[0]):
        raise LayoutError("ROOM_NOT_ADJACENT", "门洞全宽须与墙体两侧不同的房间相邻",
                          elementId=doorway.id, roomIds=doorway.room_ids)
    if (doorway.swing is not None and doorway.swing.room_id is not None
            and doorway.swing.room_id not in doorway.room_ids):
        raise LayoutError("INVALID_DOOR_SWING", "门扇开启方向必须是门洞两侧的房间之一",
                          elementId=doorway.id, roomId=doorway.swing.room_id)


def _check_window(
    window: Window,
    rooms: dict[str, Polygon],
    walls: dict[str, Wall],
) -> None:
    wall = walls.get(window.wall_id)
    if wall is None:
        raise LayoutError("UNKNOWN_WALL", "窗户引用的墙体不存在",
                          elementId=window.id, wallId=window.wall_id)
    _check_opening_span(window, wall)
    _check_opening_vertical(window, wall)
    if window.room_id is not None:
        room_polygon = rooms.get(window.room_id)
        if room_polygon is None:
            raise LayoutError("UNKNOWN_ROOM", "窗户所属房间不存在",
                              elementId=window.id, roomId=window.room_id)
        if not _adjacent_sides(wall, window.offset_cm, window.width_cm, room_polygon):
            raise LayoutError("ROOM_NOT_ADJACENT", "窗户全宽须与所属房间相邻",
                              elementId=window.id, roomId=window.room_id)


def _check_opening_overlap(openings: list[Doorway | Window]) -> None:
    intervals: list[tuple[str, float, float, float, float, str]] = []
    for opening in openings:
        intervals.append((
            opening.wall_id,
            opening.offset_cm - opening.width_cm / 2,
            opening.offset_cm + opening.width_cm / 2,
            opening.bottom_cm,
            opening.bottom_cm + opening.height_cm,
            opening.id,
        ))
    for left, right in combinations(intervals, 2):
        if left[0] != right[0]:
            continue
        horizontal = min(left[2], right[2]) - max(left[1], right[1])
        vertical = min(left[4], right[4]) - max(left[3], right[3])
        if horizontal > EPSILON and vertical > EPSILON:
            raise LayoutError("OPENING_OVERLAP", "同一墙体上的开口不能重叠",
                              wallId=left[0], elementIds=[left[5], right[5]])


DOORWAY_CLEARANCE_CM = 60.0


def _unchanged_item(item: Item, previous: FloorLayout | None) -> bool:
    """旧布局里已经存在且位置未变的元素，允许保持原样，避免升级后无法保存。"""
    if previous is None:
        return False
    old = next((candidate for candidate in previous.items if candidate.id == item.id), None)
    return (old is not None
            and old.anchor_type == item.anchor_type
            and old.wall_id == item.wall_id
            and old.position == item.position
            and old.dimensions == item.dimensions)


def _check_item_relations(
    floor: FloorLayout,
    item_types: dict[str, ItemType],
    walls: dict[str, Wall],
    previous: FloorLayout | None,
) -> None:
    """检查窗帘与窗户、门口通行区等跨元素规则。"""
    for item in floor.items:
        category = item_types[item.item_type_id].category if item.item_type_id in item_types else None
        if category != "curtain" and item.item_type_id != "builtin.curtain":
            continue
        if item.anchor_type != "wall" or item.wall_id is None:
            continue
        if _unchanged_item(item, previous):
            continue
        left = item.position.offset_cm - item.dimensions.width_cm / 2
        right = item.position.offset_cm + item.dimensions.width_cm / 2
        covered = any(
            window.wall_id == item.wall_id
            and min(right, window.offset_cm + window.width_cm / 2)
            - max(left, window.offset_cm - window.width_cm / 2) > EPSILON
            for window in floor.windows
        )
        if not covered:
            raise LayoutError("ITEM_REQUIRES_WINDOW", "窗帘需要安装在窗户所在的墙段",
                              itemId=item.id, wallId=item.wall_id)

    for doorway in floor.doorways:
        wall = walls.get(doorway.wall_id)
        if wall is None:
            continue
        dx, dy, length = _wall_frame(wall)
        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux
        center_x, center_y = _point_on_wall(wall, doorway.offset_cm)
        half = doorway.width_cm / 2
        depth = wall.thickness_cm / 2 + DOORWAY_CLEARANCE_CM
        clearance = Polygon([
            (center_x - ux * half - nx * depth, center_y - uy * half - ny * depth),
            (center_x + ux * half - nx * depth, center_y + uy * half - ny * depth),
            (center_x + ux * half + nx * depth, center_y + uy * half + ny * depth),
            (center_x - ux * half + nx * depth, center_y - uy * half + ny * depth),
        ])
        for item in floor.items:
            if item.anchor_type != "floor" or not isinstance(item.position, FloorPosition):
                continue
            if _unchanged_item(item, previous):
                continue
            footprint = _item_footprint(item.position.x_cm, item.position.y_cm,
                                        item.dimensions, item.rotation_deg)
            if footprint.intersection(clearance).area > 1.0:
                raise LayoutError("ITEM_BLOCKS_DOORWAY", "门口需要留出通行空间",
                                  itemId=item.id, doorwayId=doorway.id)


def _check_floor(floor: FloorLayout, boundary: Polygon, height: float,
                 item_types: dict[str, ItemType] | None = None,
                 previous: FloorLayout | None = None) -> None:
    require_unique((room.id for room in floor.rooms), "room")
    require_unique((wall.id for wall in floor.walls), "wall")
    require_unique((element.id for element in [*floor.doorways, *floor.windows, *floor.items]), "element")

    room_polygons = {
        room.id: boundary_polygon(room.vertices, roomId=room.id, floorId=floor.id)
        for room in floor.rooms
    }
    room_records = {room.id: room for room in floor.rooms}
    for room_id, polygon in room_polygons.items():
        if not boundary.covers(polygon):
            raise LayoutError("ROOM_OUTSIDE_FLOOR", "房间轮廓超出楼层", roomId=room_id, floorId=floor.id)
        room = room_records[room_id]
        if room.floor_offset_cm + room.ceiling_height_cm > height + EPSILON:
            raise LayoutError("ROOM_HEIGHT_EXCEEDED", "房间地面偏移与净高超出楼层高度",
                              roomId=room_id, floorId=floor.id)
    for (left_id, left), (right_id, right) in combinations(room_polygons.items(), 2):
        if left.relate_pattern(right, "T********"):
            raise LayoutError("ROOMS_OVERLAP", "同一层的房间内部不能重叠",
                              roomIds=[left_id, right_id])

    wall_records: dict[str, Wall] = {wall.id: wall for wall in floor.walls}
    for wall in floor.walls:
        line = LineString([(wall.start.x_cm, wall.start.y_cm), (wall.end.x_cm, wall.end.y_cm)])
        if line.length == 0 or wall.height_cm > height + EPSILON or not boundary.covers(line):
            raise LayoutError("INVALID_WALL_PLACEMENT", "墙段须有长度且位于本层范围内",
                              wallId=wall.id, floorId=floor.id)

    for doorway in floor.doorways:
        _check_doorway(doorway, room_polygons, wall_records)
    for window in floor.windows:
        _check_window(window, room_polygons, wall_records)
    _check_opening_overlap([*floor.doorways, *floor.windows])

    for item in floor.items:
        _check_item(item, room_polygons, room_records, wall_records)
    _check_item_relations(floor, item_types or {}, wall_records, previous)


def check_layout(home: HomeLayout, item_types: dict[str, ItemType] | None = None,
                 previous: HomeLayout | None = None) -> HomeLayout:
    if home.schema_version != SCHEMA_VERSION:
        raise LayoutError("UNSUPPORTED_LAYOUT_VERSION", "不支持的布局 schema 版本",
                          schemaVersion=home.schema_version)
    if home.coordinate_system_version != COORDINATE_SYSTEM_VERSION:
        raise LayoutError("UNSUPPORTED_LAYOUT_VERSION", "不支持的坐标系统版本",
                          coordinateSystemVersion=home.coordinate_system_version)
    if not home.floors:
        raise LayoutError("EMPTY_LAYOUT", "房屋至少需要一个楼层")
    outer = boundary_polygon(home.boundary)
    require_unique((floor.id for floor in home.floors), "floor")

    floor_room_ids: list[str] = []
    floor_element_ids: list[str] = []
    floors: list[FloorLayout] = []
    elevation = 0.0
    for level, floor in enumerate(home.floors):
        height = floor.height_cm
        if height <= 0:
            raise LayoutError("INVALID_FLOOR_HEIGHT", "层高必须为正", floorId=floor.id)
        floor_boundary = outer if floor.boundary is None else boundary_polygon(
            floor.boundary, floorId=floor.id)
        if not outer.covers(floor_boundary):
            raise LayoutError("FLOOR_OUTSIDE_HOME", "楼层轮廓超出房屋轮廓", floorId=floor.id)
        _check_floor(floor, floor_boundary, height, item_types,
                     next((candidate for candidate in previous.floors if candidate.id == floor.id), None)
                     if previous is not None else None)
        floor_room_ids.extend(room.id for room in floor.rooms)
        floor_element_ids.extend(
            element.id for element in [*floor.doorways, *floor.windows, *floor.items])
        floors.append(floor.model_copy(update={
            "level": level,
            "elevation_cm": elevation,
            "height_cm": height,
        }))
        elevation += height

    require_unique(floor_room_ids, "room")
    require_unique(floor_element_ids, "element")
    if not isfinite(elevation):
        raise LayoutError("INVALID_FLOOR_HEIGHT", "房屋总高超出可计算范围")
    return home.model_copy(update={"floors": floors})


def view(home: HomeLayout) -> HomeView:
    elevation = 0.0
    floors: list[FloorView] = []
    for level, floor in enumerate(home.floors):
        data = floor.model_dump()
        data.update({
            "level": level,
            "elevation_cm": elevation,
            "boundary": home.boundary if floor.boundary is None else floor.boundary,
            "home_revision": home.revision,
        })
        floors.append(FloorView(**data))
        elevation += floor.height_cm
    x_values = [point.x_cm for point in home.boundary]
    y_values = [point.y_cm for point in home.boundary]
    return HomeView(**home.model_dump(exclude={"floors"}), floors=floors,
                    total_height_cm=elevation,
                    width_cm=max(x_values) - min(x_values),
                    depth_cm=max(y_values) - min(y_values))


def _import_item(item: Item, rooms: dict[str, Polygon], walls: dict[str, Wall]) -> Item:
    # 源房间编号只在目标层也存在时才能作为墙面朝向提示。
    if isinstance(item.position, WallPosition):
        wall = walls.get(item.wall_id) if item.wall_id else None
        if wall is None:
            raise LayoutError("UNKNOWN_WALL", "请指定目标楼层的墙体",
                              itemId=item.id, wallId=item.wall_id)
        candidates = [
            room_id for room_id, polygon in rooms.items()
            if _adjacent_sides(wall, item.position.offset_cm, item.dimensions.width_cm, polygon)
        ]
        if item.room_id in candidates:
            candidates = [item.room_id]
    else:
        footprint = _item_footprint(item.position.x_cm, item.position.y_cm,
                                    item.dimensions, item.rotation_deg)
        candidates = [room_id for room_id, polygon in rooms.items() if polygon.covers(footprint)]
    if len(candidates) != 1:
        raise LayoutError("IMPORT_ROOM_UNRESOLVED", "无法唯一确定目标楼层的房间",
                          itemId=item.id, roomIds=candidates)
    return item.model_copy(update={"room_id": candidates[0], "device_id": None})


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

    def item_types(self) -> list[ItemType]:
        return self._repository.item_types()

    def device_types(self) -> list[DeviceType]:
        return self._repository.device_types()

    def create_item_type(self, request: CreateItemType) -> ItemType:
        check_config_schema(request.config_schema)
        type_id = request.id or f"custom.{uuid4().hex[:12]}"
        if self._repository.item_type(type_id) is not None:
            raise LayoutError("ITEM_TYPE_EXISTS", "物品模板标识已存在", 409, typeId=type_id)
        item_type = ItemType(id=type_id, **request.model_dump(exclude={"id"}))
        check_item_type(item_type)
        self._repository.save_item_type(item_type)
        return item_type

    def update_item_type(self, type_id: str, request: SaveItemType) -> ItemType:
        check_config_schema(request.config_schema)
        if self._repository.item_type(type_id) is None:
            raise LayoutError("ITEM_TYPE_NOT_FOUND", "物品模板不存在", 404, typeId=type_id)
        item_type = ItemType(id=type_id, **request.model_dump())
        check_item_type(item_type)
        self._repository.save_item_type(item_type)
        return item_type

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
            default_height = 280.0 if request.total_height_cm is None else (
                request.total_height_cm / request.floor_count)
            if default_height <= 0:
                raise LayoutError("INVALID_FLOOR_HEIGHT", "层高必须为正")
            floors = [
                FloorLayout(
                    id=uuid4().hex,
                    name=f"{level + 1} 层",
                    revision=0,
                    level=level,
                    elevation_cm=0.0,
                    height_cm=default_height,
                    boundary=None,
                    rooms=[], walls=[], doorways=[], windows=[], items=[],
                )
                for level in range(request.floor_count)
            ]
            return check_layout(HomeLayout(
                id="home", name=request.name, revision=0, boundary=boundary,
                default_floor_height_cm=default_height, floors=floors,
            ))

        return view(self._repository.update(change))

    def preview_archive(self, request: PreviewArchive) -> ArchiveImpact:
        require_unique(request.removed_floor_ids, "floor")
        return self._repository.preview_archive(request)

    def save(self, request: SaveHome) -> HomeView:
        item_types = {item_type.id: item_type for item_type in self._repository.item_types()}

        def change(current: HomeLayout | None) -> HomeLayout:
            home = require_home(current)
            check_revision(request.revision, home.revision, entity="home")
            require_unique((floor.id for floor in request.floors), "floor")
            require_unique(request.removed_floor_ids, "floor")
            existing = {f.id: f for f in home.floors}
            omitted = existing.keys() - {f.id for f in request.floors}
            if omitted != set(request.removed_floor_ids):
                raise LayoutError("FLOOR_REMOVAL_MISMATCH", "请逐层明确要删除的楼层，重新核对后再保存")
            if len(omitted) == len(existing):
                raise LayoutError("LAST_FLOOR", "请至少保留一个已保存的楼层")
            if omitted:
                removed = [existing[key] for key in omitted]
                rooms = {r.id for f in removed for r in f.rooms}
                elements = {e.id for f in removed for e in (*f.items, *f.doorways, *f.windows)}
                for draft in request.floors:
                    if (any(r.id in rooms for r in draft.rooms)
                            or any(e.id in elements for e in (*draft.items, *draft.doorways, *draft.windows))):
                        raise LayoutError("ARCHIVE_ID_CONFLICT", "归档楼层中的房间或物品不能同时迁入其他楼层")
            elif request.archive_token is not None:
                raise LayoutError("INVALID_ARCHIVE", "未选择要删除的楼层")

            default_height = request.default_floor_height_cm
            base_heights: list[float] = []
            for draft in request.floors:
                previous = existing.get(draft.id)
                base = draft.height_cm or (previous.height_cm if previous is not None else default_height)
                base_heights.append(base)
            delta = 0.0
            if request.target_total_height_cm is not None:
                current_total = sum(base_heights)
                if not isfinite(current_total):
                    raise LayoutError("INVALID_FLOOR_HEIGHT", "房屋总高超出可计算范围")
                delta = (request.target_total_height_cm - current_total) / len(request.floors)
            if default_height + delta <= 0:
                raise LayoutError("INVALID_FLOOR_HEIGHT", "分摊后默认层高必须为正")

            floors: list[FloorLayout] = []
            for index, draft in enumerate(request.floors):
                previous = existing.get(draft.id)
                if previous is not None:
                    check_revision(draft.revision, previous.revision, floorId=previous.id)
                elif draft.revision not in (None, 0):
                    raise LayoutError("UNKNOWN_FLOOR", "新楼层不能沿用已保存的版本", 409, floorId=draft.id)
                height = base_heights[index] + delta
                if height <= 0:
                    raise LayoutError("INVALID_FLOOR_HEIGHT", "分摊后各层层高必须为正", floorId=draft.id)
                floors.append(FloorLayout(
                    id=draft.id,
                    name=draft.name,
                    revision=previous.revision + 1 if previous is not None else 0,
                    level=index,
                    elevation_cm=0.0,
                    height_cm=height,
                    boundary=draft.boundary if draft.boundary is not None
                    else (previous.boundary if previous is not None else None),
                    rooms=draft.rooms,
                    walls=draft.walls,
                    doorways=draft.doorways,
                    windows=draft.windows,
                    items=draft.items,
                ))
            return check_layout(HomeLayout(
                id=home.id,
                name=request.name,
                revision=home.revision + 1,
                boundary=request.boundary,
                default_floor_height_cm=default_height + delta,
                floors=floors,
            ), item_types, current)

        return view(self._repository.update(change, archive_token=request.archive_token))

    def save_floor(self, floor_id: str, request: SaveFloor) -> FloorView:
        contents = {
            "rooms": request.rooms,
            "walls": request.walls,
            "doorways": request.doorways,
            "windows": request.windows,
            "items": request.items,
        }
        return self._edit_floor(floor_id, request.home_revision, request.revision,
                                lambda floor: floor.model_copy(update=contents))

    def move_item(self, floor_id: str, item_id: str, request: MoveItem) -> FloorView:
        def move(floor: FloorLayout) -> FloorLayout:
            item = next((item for item in floor.items if item.id == item_id), None)
            if item is None:
                raise LayoutError("ITEM_NOT_FOUND", "物品不存在", 404, itemId=item_id)
            expected = {
                "floor": FloorPosition,
                "wall": WallPosition,
                "ceiling": CeilingPosition,
            }[item.anchor_type]
            if not isinstance(request.position, expected):
                raise LayoutError("INVALID_ANCHOR", "提交的位置类型与物品安装方式不一致",
                                  itemId=item_id, anchorType=item.anchor_type)
            changes: dict[str, object] = {"position": request.position}
            if request.room_id is not None:
                changes["room_id"] = request.room_id
            if request.wall_id is not None:
                changes["wall_id"] = request.wall_id
            items = [item.model_copy(update=changes) if value.id == item_id else value
                     for value in floor.items]
            return floor.model_copy(update={"items": items})

        return self._edit_floor(floor_id, request.home_revision, request.revision, move)

    def export_items(self, floor_id: str) -> ExportItems:
        floor = self.floor(floor_id)
        return ExportItems(
            format_version=2,
            source_floor_id=floor_id,
            items=[item.model_copy(update={"device_id": None}) for item in floor.items],
        )

    def import_items(self, floor_id: str, request: ImportItems) -> FloorView:
        require_unique((item.id for item in request.items), "item")
        for item in request.items:
            if self._repository.element_exists(item.id):
                raise LayoutError("ITEM_ID_CONFLICT", "导入物品标识已存在", 409, itemId=item.id)

        def append(floor: FloorLayout) -> FloorLayout:
            existing = {item.id for item in floor.items}
            for item in request.items:
                if item.id in existing:
                    raise LayoutError("ITEM_ID_CONFLICT", "导入物品标识已存在", 409, itemId=item.id)
            rooms = {room.id: boundary_polygon(room.vertices) for room in floor.rooms}
            walls = {wall.id: wall for wall in floor.walls}
            imported = [_import_item(item, rooms, walls) for item in request.items]
            return floor.model_copy(update={"items": [*floor.items, *imported]})

        return self._edit_floor(floor_id, request.home_revision, request.revision, append)

    def _edit_floor(self, floor_id: str, home_revision: int, revision: int,
                    edit: Callable[[FloorLayout], FloorLayout]) -> FloorView:
        item_types = {item_type.id: item_type for item_type in self._repository.item_types()}

        def change(current: HomeLayout | None) -> HomeLayout:
            home = require_home(current)
            # 事务内读取的是最新整屋。其他楼层的独立保存不改变本层版本，
            # 而整屋结构保存会推进全部保留层的版本，防止旧草稿覆盖新轮廓。
            if home_revision > home.revision:
                check_revision(home_revision, home.revision, entity="home")
            floor = find_floor(home, floor_id)
            check_revision(revision, floor.revision, floorId=floor_id)
            updated = edit(floor).model_copy(update={"revision": revision + 1})
            updated_home = home.model_copy(update={
                "revision": home.revision + 1,
                "floors": [updated if old.id == floor_id else old for old in home.floors],
            })
            return check_layout(updated_home, item_types, current)

        return self._floor_view(view(self._repository.update(change)), floor_id)

    @staticmethod
    def _floor_view(home: HomeView, floor_id: str) -> FloorView:
        floor = next((floor for floor in home.floors if floor.id == floor_id), None)
        if floor is None:
            raise LayoutError("FLOOR_NOT_FOUND", "楼层不存在", 404, floorId=floor_id)
        return floor
