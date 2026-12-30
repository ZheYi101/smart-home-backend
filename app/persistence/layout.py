from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
import json
from sqlite3 import Connection, Row
from uuid import uuid4

from app.application.layout import (
    ArchiveImpact,
    CeilingPosition,
    ConfigSchema,
    check_instance_properties,
    DeviceCapability,
    DeviceType,
    DeviceTypeUsage,
    Dimensions,
    Doorway,
    FloorLayout,
    FloorPosition,
    HomeLayout,
    Item,
    ItemType,
    LayoutError,
    Point,
    Room,
    PreviewArchive,
    SnapshotHome,
    check_revision,
    require_home,
    Wall,
    WallPosition,
    Window,
)
from app.persistence.floor_archive import archive_floors, inspect_archive
from app.persistence.sqlite import SQLiteDatabase


def _point_dict(point: Point) -> dict[str, float]:
    return {"x_cm": point.x_cm, "y_cm": point.y_cm}


def _boundary_list(boundary: list[Point] | None) -> list[dict[str, float]] | None:
    return None if boundary is None else [_point_dict(point) for point in boundary]


def _position_dict(position: FloorPosition | WallPosition | CeilingPosition) -> dict[str, float]:
    if isinstance(position, FloorPosition):
        return {"x_cm": position.x_cm, "y_cm": position.y_cm, "z_cm": position.z_cm}
    if isinstance(position, WallPosition):
        return {"offset_cm": position.offset_cm, "z_cm": position.z_cm}
    return {
        "x_cm": position.x_cm,
        "y_cm": position.y_cm,
        "offset_from_ceiling_cm": position.offset_from_ceiling_cm,
    }


def _dimensions_dict(dimensions: Dimensions) -> dict[str, float]:
    return {
        "width_cm": dimensions.width_cm,
        "depth_cm": dimensions.depth_cm,
        "height_cm": dimensions.height_cm,
    }


def encode_layout(home: HomeLayout) -> str:
    """把 API 模型拆成设计文档约定的纯几何 JSON，身份字段不写入。"""
    payload = {
        "schema_version": home.schema_version,
        "coordinate_system_version": home.coordinate_system_version,
        "unit": home.unit,
        "coordinate_system": home.coordinate_system.model_dump(by_alias=False),
        "boundary": _boundary_list(home.boundary),
        "default_floor_height_cm": home.default_floor_height_cm,
        "floors": [
            {
                "id": floor.id,
                "level": floor.level,
                "elevation_cm": floor.elevation_cm,
                "height_cm": floor.height_cm,
                "boundary": _boundary_list(floor.boundary),
                "rooms": [
                    {
                        "id": room.id,
                        "floor_offset_cm": room.floor_offset_cm,
                        "ceiling_height_cm": room.ceiling_height_cm,
                        "vertices": _boundary_list(room.vertices),
                    }
                    for room in floor.rooms
                ],
                "walls": [
                    {
                        "id": wall.id,
                        "start": _point_dict(wall.start),
                        "end": _point_dict(wall.end),
                        "height_cm": wall.height_cm,
                        "thickness_cm": wall.thickness_cm,
                    }
                    for wall in floor.walls
                ],
                "doorways": [
                    {
                        "id": doorway.id,
                        "wall_id": doorway.wall_id,
                        "room_ids": doorway.room_ids,
                        "offset_cm": doorway.offset_cm,
                        "width_cm": doorway.width_cm,
                        "bottom_cm": doorway.bottom_cm,
                        "height_cm": doorway.height_cm,
                    }
                    for doorway in floor.doorways
                ],
                "windows": [
                    {
                        "id": window.id,
                        "wall_id": window.wall_id,
                        "room_id": window.room_id,
                        "offset_cm": window.offset_cm,
                        "width_cm": window.width_cm,
                        "bottom_cm": window.bottom_cm,
                        "height_cm": window.height_cm,
                    }
                    for window in floor.windows
                ],
                "items": [
                    {
                        "id": item.id,
                        "anchor_type": item.anchor_type,
                        "room_id": item.room_id,
                        "wall_id": item.wall_id,
                        "dimensions": _dimensions_dict(item.dimensions),
                        "position": _position_dict(item.position),
                        "rotation_deg": item.rotation_deg,
                    }
                    for item in floor.items
                ],
            }
            for floor in home.floors
        ],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class SQLiteLayoutRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database
        self._location_cache: tuple[str, dict[str, tuple[str, str | None]]] | None = None

    def read(self) -> HomeLayout | None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN")
            return self._read(connection)

    def _read(self, connection: Connection) -> HomeLayout | None:
        home = connection.execute(
            "SELECT id, name, revision, layout_json FROM own_homes"
        ).fetchone()
        if home is None:
            return None
        try:
            snapshot = SnapshotHome.model_validate_json(home["layout_json"])
        except ValueError as error:
            raise RuntimeError(f"房屋布局 JSON 无法解析：{error}") from error

        floor_meta = {
            row["id"]: row
            for row in connection.execute(
                "SELECT id, name, revision FROM own_floors WHERE home_id = ?", (home["id"],)
            )
        }
        room_meta = {
            row["id"]: row
            for row in connection.execute(
                "SELECT id, name, room_type FROM own_rooms WHERE archived_at IS NULL"
            )
        }
        item_meta = {
            row["id"]: row
            for row in connection.execute("""
                SELECT id, element_kind, item_type_id, name, properties_json, anchor_type
                FROM own_items WHERE archived_at IS NULL
            """)
        }
        device_meta = {
            row["item_id"]: row["id"]
            for row in connection.execute(
                "SELECT id, item_id FROM own_devices WHERE archived_at IS NULL"
            )
        }

        floors: list[FloorLayout] = []
        for floor in snapshot.floors:
            meta = floor_meta.get(floor.id)
            rooms: list[Room] = []
            for room in floor.rooms:
                identity = room_meta.get(room.id)
                if identity is None:
                    raise RuntimeError(f"布局房间缺少身份记录：{room.id}")
                rooms.append(Room(
                    id=room.id,
                    name=identity["name"],
                    room_type=identity["room_type"],
                    floor_offset_cm=room.floor_offset_cm,
                    ceiling_height_cm=room.ceiling_height_cm,
                    vertices=room.vertices,
                ))
            items = [self._read_item(item, item_meta, device_meta) for item in floor.items]
            doorways = [
                self._read_doorway(doorway, item_meta, device_meta) for doorway in floor.doorways
            ]
            windows = [
                self._read_window(window, item_meta, device_meta) for window in floor.windows
            ]
            floors.append(FloorLayout(
                id=floor.id,
                name=meta["name"] if meta is not None else f"{floor.level + 1} 层",
                revision=meta["revision"] if meta is not None else 0,
                level=floor.level,
                elevation_cm=floor.elevation_cm,
                height_cm=floor.height_cm,
                boundary=floor.boundary,
                rooms=rooms,
                walls=[
                    Wall(id=wall.id, start=wall.start, end=wall.end,
                         thickness_cm=wall.thickness_cm, height_cm=wall.height_cm)
                    for wall in floor.walls
                ],
                doorways=doorways,
                windows=windows,
                items=items,
            ))

        return HomeLayout(
            id=home["id"],
            name=home["name"],
            revision=home["revision"],
            schema_version=snapshot.schema_version,
            coordinate_system_version=snapshot.coordinate_system_version,
            unit=snapshot.unit,
            coordinate_system=snapshot.coordinate_system,
            boundary=snapshot.boundary,
            default_floor_height_cm=snapshot.default_floor_height_cm,
            floors=floors,
        )

    @staticmethod
    def _read_item(
        item,
        item_meta: dict[str, Row],
        device_meta: dict[str, str],
    ) -> Item:
        identity = item_meta.get(item.id)
        if identity is None:
            raise RuntimeError(f"布局元素缺少身份记录：{item.id}")
        if identity["element_kind"] != "item":
            raise RuntimeError(f"布局元素类别不一致：{item.id}")
        if identity["anchor_type"] != item.anchor_type:
            raise RuntimeError(f"布局元素安装方式不一致：{item.id}")
        return Item(
            id=item.id,
            item_type_id=identity["item_type_id"],
            name=identity["name"],
            properties=json.loads(identity["properties_json"]),
            anchor_type=identity["anchor_type"],
            room_id=item.room_id,
            wall_id=item.wall_id,
            dimensions=item.dimensions,
            position=item.position,
            rotation_deg=item.rotation_deg,
            device_id=device_meta.get(item.id),
        )

    @staticmethod
    def _read_doorway(
        doorway,
        item_meta: dict[str, Row],
        device_meta: dict[str, str],
    ) -> Doorway:
        identity = item_meta.get(doorway.id)
        if identity is None:
            raise RuntimeError(f"布局元素缺少身份记录：{doorway.id}")
        if identity["element_kind"] != "doorway":
            raise RuntimeError(f"布局元素类别不一致：{doorway.id}")
        return Doorway(
            id=doorway.id,
            item_type_id=identity["item_type_id"],
            name=identity["name"],
            properties=json.loads(identity["properties_json"]),
            wall_id=doorway.wall_id,
            room_ids=doorway.room_ids,
            offset_cm=doorway.offset_cm,
            width_cm=doorway.width_cm,
            bottom_cm=doorway.bottom_cm,
            height_cm=doorway.height_cm,
            device_id=device_meta.get(doorway.id),
        )

    @staticmethod
    def _read_window(
        window,
        item_meta: dict[str, Row],
        device_meta: dict[str, str],
    ) -> Window:
        identity = item_meta.get(window.id)
        if identity is None:
            raise RuntimeError(f"布局元素缺少身份记录：{window.id}")
        if identity["element_kind"] != "window":
            raise RuntimeError(f"布局元素类别不一致：{window.id}")
        return Window(
            id=window.id,
            item_type_id=identity["item_type_id"],
            name=identity["name"],
            properties=json.loads(identity["properties_json"]),
            wall_id=window.wall_id,
            room_id=window.room_id,
            offset_cm=window.offset_cm,
            width_cm=window.width_cm,
            bottom_cm=window.bottom_cm,
            height_cm=window.height_cm,
            device_id=device_meta.get(window.id),
        )

    def preview_archive(self, request: PreviewArchive) -> ArchiveImpact:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN")
            home = require_home(self._read(connection))
            check_revision(request.revision, home.revision, entity="home")
            return inspect_archive(connection, home, set(request.removed_floor_ids)).impact

    def update(self, change: Callable[[HomeLayout | None], HomeLayout],
               *, archive_token: str | None = None) -> HomeLayout:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = self._read(connection)
            updated = change(previous)
            if previous is not None:
                removed = {f.id for f in previous.floors} - {f.id for f in updated.floors}
                if removed:
                    archive_floors(connection, previous, removed, archive_token,
                                   datetime.now(UTC).isoformat(timespec="milliseconds"))
            self._save(connection, previous, updated)
            self._end_moved_sessions(connection)
            saved = self._read(connection)
            if saved is None:
                raise RuntimeError("布局保存后未找到房屋")
            return saved

    def _end_moved_sessions(self, connection: Connection) -> None:
        # 同一次事务收尾，读者不会看到“新房间 + 旧会话”。
        active = connection.execute("""
            SELECT t.id, t.room_id, d.item_id
            FROM own_temperature_sessions t JOIN own_devices d ON t.device_id = d.id
            WHERE t.ended_at IS NULL
        """).fetchall()
        if not active:
            return
        locations = self.item_locations(connection)
        for row in active:
            location = locations.get(row["item_id"])
            if location is None or location[1] != row["room_id"]:
                connection.execute("""
                    UPDATE temperature_sessions
                    SET ended_at = ?, calculation_json = json_set(calculation_json, '$.endReason', ?)
                    WHERE owner_id = current_owner() AND id = ? AND ended_at IS NULL
                """, (datetime.now(UTC).isoformat(timespec="milliseconds"),
                      "设备已移动或移除，原房间自动温控结束", row["id"]))

    def _save(
        self,
        connection: Connection,
        previous: HomeLayout | None,
        updated: HomeLayout,
    ) -> None:
        now = datetime.now(UTC).isoformat(timespec="milliseconds")
        connection.execute("""
            INSERT INTO homes (id, name, layout_json, revision) VALUES (?, ?, ?, ?)
            ON CONFLICT(owner_id, id) DO UPDATE SET name=excluded.name, layout_json=excluded.layout_json,
                revision=excluded.revision
        """, (updated.id, updated.name, encode_layout(updated), updated.revision))

        templates = {
            row["id"]: row
            for row in connection.execute(
                "SELECT id, element_kind, device_type_id, default_anchor_type, config_schema_json FROM own_item_types"
            )
        }
        active_room_ids: set[str] = set()
        active_element_ids: set[str] = set()

        for floor in updated.floors:
            saved_floor = connection.execute("""
                INSERT INTO floors (id, home_id, name, revision, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, id) DO UPDATE SET home_id=excluded.home_id, name=excluded.name,
                    revision=excluded.revision, updated_at=excluded.updated_at
                WHERE floors.archived_at IS NULL
            """, (floor.id, updated.id, floor.name, floor.revision, now))
            if not saved_floor.rowcount:
                raise LayoutError("FLOOR_ARCHIVED", "已归档的楼层标识不能复用", 409, floorId=floor.id)

            for room in floor.rooms:
                saved_room = connection.execute("""
                    INSERT INTO rooms (id, name, room_type, archived_at) VALUES (?, ?, ?, NULL)
                    ON CONFLICT(owner_id, id) DO UPDATE SET name=excluded.name, room_type=excluded.room_type
                    WHERE rooms.archived_at IS NULL
                """, (room.id, room.name, room.room_type))
                if saved_room.rowcount == 0:
                    raise LayoutError("ROOM_ARCHIVED", "已归档的房间标识不能复用", 409, roomId=room.id)
                active_room_ids.add(room.id)

            for element in [*floor.doorways, *floor.windows, *floor.items]:
                self._save_element(connection, element, templates, now)
                active_element_ids.add(element.id)

        if previous is None:
            return

        for floor in previous.floors:
            for room in floor.rooms:
                if room.id not in active_room_ids:
                    connection.execute("UPDATE rooms SET archived_at = ? WHERE owner_id = current_owner() AND id = ?", (now, room.id))
            for element in [*floor.doorways, *floor.windows, *floor.items]:
                if element.id not in active_element_ids:
                    self._archive_element(connection, element, now)

    @staticmethod
    def _save_element(
        connection: Connection,
        element: Item | Doorway | Window,
        templates: dict[str, Row],
        now: str,
    ) -> None:
        template = templates.get(element.item_type_id)
        if template is None:
            raise LayoutError("UNKNOWN_ITEM_TYPE", "物品模板不存在",
                              elementId=element.id, typeId=element.item_type_id)
        check_instance_properties(
            ConfigSchema.model_validate_json(template["config_schema_json"]),
            element.properties, element.id,
        )
        if template["element_kind"] != element.element_kind:
            raise LayoutError("ITEM_TYPE_KIND_MISMATCH", "元素类别与模板类别不一致",
                              elementId=element.id, typeId=element.item_type_id)
        anchor_type = element.anchor_type if isinstance(element, Item) else "wall"
        if template["default_anchor_type"] != anchor_type:
            raise LayoutError("ANCHOR_TYPE_MISMATCH", "元素安装方式与模板默认安装方式不一致",
                              elementId=element.id, anchorType=anchor_type)

        existing = connection.execute(
            "SELECT element_kind, archived_at FROM own_items WHERE id = ?", (element.id,)
        ).fetchone()
        if existing is not None:
            if existing["element_kind"] != element.element_kind:
                raise LayoutError("ELEMENT_KIND_MISMATCH", "元素标识已被其他类别使用",
                                  elementId=element.id, elementKind=element.element_kind)
            if existing["archived_at"] is not None:
                raise LayoutError("ELEMENT_ARCHIVED", "已归档的元素标识不能复用", 409,
                                  elementId=element.id)

        device = connection.execute(
            "SELECT id, device_type_id FROM own_devices WHERE item_id = ? AND archived_at IS NULL",
            (element.id,),
        ).fetchone()
        if element.device_id is not None and (device is None or device["id"] != element.device_id):
            raise LayoutError("INVALID_DEVICE_BINDING", "元素的设备标识由服务端分配",
                              elementId=element.id)
        if device is not None and device["device_type_id"] != template["device_type_id"]:
            raise LayoutError("DEVICE_TYPE_CONFLICT", "不能用布局保存更改已绑定设备的类型", 409,
                              elementId=element.id)

        connection.execute("""
            INSERT INTO items (id, element_kind, item_type_id, name, properties_json, anchor_type, archived_at)
            VALUES (?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(owner_id, id) DO UPDATE SET item_type_id=excluded.item_type_id, name=excluded.name,
                properties_json=excluded.properties_json, anchor_type=excluded.anchor_type,
                archived_at=NULL
        """, (
            element.id,
            element.element_kind,
            element.item_type_id,
            element.name,
            json.dumps(element.properties, ensure_ascii=False),
            anchor_type,
        ))

        if device is not None:
            connection.execute(
                "UPDATE devices SET archived_at = NULL WHERE owner_id = current_owner() AND id = ?", (device["id"],)
            )
            return

        device_type_id = template["device_type_id"]
        if device_type_id is None:
            return
        capabilities = connection.execute("""
            SELECT capability_key, default_json FROM own_device_capabilities WHERE device_type_id = ?
        """, (device_type_id,))
        state = {row["capability_key"]: json.loads(row["default_json"]) for row in capabilities}
        connection.execute("""
            INSERT INTO devices (id, item_id, device_type_id, online, state_json, updated_at)
            VALUES (?, ?, ?, 1, ?, ?)
        """, (uuid4().hex, element.id, device_type_id,
              json.dumps(state, ensure_ascii=False), now))

    @staticmethod
    def _archive_element(
        connection: Connection,
        element: Item | Doorway | Window,
        now: str,
    ) -> None:
        if element.device_id is not None:
            scene = connection.execute(
                "SELECT scene_id FROM own_scene_actions WHERE device_id = ? LIMIT 1",
                (element.device_id,),
            ).fetchone()
            pending = connection.execute("""
                SELECT request_id FROM own_device_commands
                WHERE device_id = ? AND status IN ('pending', 'running') LIMIT 1
            """, (element.device_id,)).fetchone()
            if scene is not None or pending is not None:
                raise LayoutError("DEVICE_IN_USE", "请先解除场景引用并等待设备命令结束", 409,
                                  elementId=element.id)
            connection.execute("UPDATE devices SET archived_at = ? WHERE owner_id = current_owner() AND id = ?",
                               (now, element.device_id))
        connection.execute("UPDATE items SET archived_at = ? WHERE owner_id = current_owner() AND id = ?", (now, element.id))

    def item_types(self) -> list[ItemType]:
        with closing(self._database.connect()) as connection:
            rows = connection.execute("""
                SELECT id, element_kind, name, category, width_cm, depth_cm, height_cm,
                       icon_ref, image_ref, default_anchor_type, config_schema_json,
                       render_key, device_type_id
                FROM own_item_types ORDER BY element_kind, category, name, id
            """)
            return [self._item_type(row) for row in rows]

    @staticmethod
    def _item_type(row: Row) -> ItemType:
        return ItemType(
            id=row["id"],
            element_kind=row["element_kind"],
            name=row["name"],
            category=row["category"],
            width_cm=row["width_cm"],
            depth_cm=row["depth_cm"],
            height_cm=row["height_cm"],
            icon_ref=row["icon_ref"],
            image_ref=row["image_ref"],
            default_anchor_type=row["default_anchor_type"],
            config_schema=json.loads(row["config_schema_json"]),
            render_key=row["render_key"],
            device_type_id=row["device_type_id"],
        )

    def item_type(self, type_id: str) -> ItemType | None:
        with closing(self._database.connect()) as connection:
            row = connection.execute("""
                SELECT id, element_kind, name, category, width_cm, depth_cm, height_cm,
                       icon_ref, image_ref, default_anchor_type, config_schema_json,
                       render_key, device_type_id
                FROM own_item_types WHERE id = ?
            """, (type_id,)).fetchone()
            return None if row is None else self._item_type(row)

    def save_item_type(self, item_type: ItemType) -> None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            conflict = connection.execute("""
                SELECT id FROM own_item_types
                WHERE element_kind = ? AND name = ? AND id <> ?
            """, (item_type.element_kind, item_type.name, item_type.id)).fetchone()
            if conflict is not None:
                raise LayoutError("ITEM_TYPE_NAME_EXISTS", "物品模板名称已存在", 409,
                                  name=item_type.name, elementKind=item_type.element_kind)
            if item_type.device_type_id is not None:
                device_type = connection.execute(
                    "SELECT 1 FROM own_device_types WHERE id = ?", (item_type.device_type_id,)
                ).fetchone()
                if device_type is None:
                    raise LayoutError("UNKNOWN_DEVICE_TYPE", "设备类型不存在", 422,
                                      typeId=item_type.device_type_id)
            existing = connection.execute("""
                SELECT element_kind, default_anchor_type, device_type_id
                FROM own_item_types WHERE id = ?
            """, (item_type.id,)).fetchone()
            if existing is not None:
                for instance in connection.execute("""
                    SELECT id, properties_json FROM own_items
                    WHERE item_type_id = ? AND archived_at IS NULL
                """, (item_type.id,)):
                    check_instance_properties(item_type.config_schema,
                                              json.loads(instance["properties_json"]), instance["id"])
                changed = (
                    existing["element_kind"] != item_type.element_kind
                    or existing["default_anchor_type"] != item_type.default_anchor_type
                    or existing["device_type_id"] != item_type.device_type_id
                )
                if changed:
                    used = connection.execute(
                        "SELECT 1 FROM own_items WHERE item_type_id = ? LIMIT 1", (item_type.id,)
                    ).fetchone()
                    if used is not None:
                        raise LayoutError(
                            "ITEM_TYPE_IN_USE",
                            "已有元素使用该模板，不能修改类别、安装方式或设备类型",
                            409, typeId=item_type.id,
                        )
            connection.execute("""
                INSERT INTO item_types
                    (id, element_kind, name, category, width_cm, depth_cm, height_cm,
                     icon_ref, image_ref, default_anchor_type, config_schema_json,
                     render_key, device_type_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, id) DO UPDATE SET element_kind=excluded.element_kind,
                    name=excluded.name, category=excluded.category, width_cm=excluded.width_cm,
                    depth_cm=excluded.depth_cm, height_cm=excluded.height_cm,
                    icon_ref=excluded.icon_ref, image_ref=excluded.image_ref,
                    default_anchor_type=excluded.default_anchor_type,
                    config_schema_json=excluded.config_schema_json,
                    render_key=excluded.render_key, device_type_id=excluded.device_type_id
            """, (
                item_type.id, item_type.element_kind, item_type.name, item_type.category,
                item_type.width_cm, item_type.depth_cm, item_type.height_cm,
                item_type.icon_ref, item_type.image_ref, item_type.default_anchor_type,
                item_type.config_schema.model_dump_json(by_alias=True, exclude_none=True),
                item_type.render_key, item_type.device_type_id,
            ))

    def device_types(self) -> list[DeviceType]:
        with closing(self._database.connect()) as connection:
            rows = connection.execute("""
                SELECT dt.id AS device_type_id, dt.name AS device_name,
                       dc.capability_key, dc.value_type, dc.writable, dc.unit,
                       dc.constraints_json, dc.default_json
                FROM own_device_types AS dt
                LEFT JOIN own_device_capabilities AS dc ON dc.device_type_id = dt.id
                ORDER BY dt.name, dt.id, dc.capability_key
            """)
            grouped: dict[str, dict] = {}
            for row in rows:
                entry = grouped.setdefault(row["device_type_id"], {
                    "name": row["device_name"],
                    "capabilities": [],
                })
                if row["capability_key"] is not None:
                    entry["capabilities"].append(self._capability(row))
            return [
                DeviceType(id=type_id, name=entry["name"], capabilities=entry["capabilities"])
                for type_id, entry in grouped.items()
            ]

    def device_type(self, type_id: str) -> DeviceType | None:
        with closing(self._database.connect()) as connection:
            type_row = connection.execute(
                "SELECT id, name FROM own_device_types WHERE id = ?", (type_id,)
            ).fetchone()
            if type_row is None:
                return None
            rows = connection.execute("""
                SELECT device_type_id, capability_key, value_type, writable, unit,
                       constraints_json, default_json
                FROM own_device_capabilities WHERE device_type_id = ? ORDER BY capability_key
            """, (type_id,))
            return DeviceType(id=type_id, name=type_row["name"],
                              capabilities=[self._capability(row) for row in rows])

    @staticmethod
    def _capability(row: Row) -> DeviceCapability:
        constraints = json.loads(row["constraints_json"])
        return DeviceCapability(
            key=row["capability_key"],
            value_type=row["value_type"],
            writable=bool(row["writable"]),
            unit=row["unit"],
            minimum=constraints.get("min"),
            maximum=constraints.get("max"),
            options=constraints.get("options"),
            default_value=json.loads(row["default_json"]),
        )

    def device_type_usage(self, type_id: str) -> DeviceTypeUsage:
        with closing(self._database.connect()) as connection:
            states = [
                json.loads(row["state_json"])
                for row in connection.execute("""
                    SELECT state_json FROM own_devices
                    WHERE device_type_id = ? AND archived_at IS NULL
                """, (type_id,))
            ]
            scene_keys = [
                row["capability_key"]
                for row in connection.execute("""
                    SELECT DISTINCT sa.capability_key
                    FROM own_scene_actions AS sa
                    JOIN own_devices AS d ON d.id = sa.device_id
                    WHERE d.device_type_id = ? AND sa.capability_key IS NOT NULL
                """, (type_id,))
            ]
            return DeviceTypeUsage(states=states, scene_keys=scene_keys)

    def save_device_type(self, device_type: DeviceType) -> None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            conflict = connection.execute(
                "SELECT id FROM own_device_types WHERE name = ? AND id <> ?",
                (device_type.name, device_type.id),
            ).fetchone()
            if conflict is not None:
                raise LayoutError("DEVICE_TYPE_NAME_EXISTS", "设备类型名称已存在", 409,
                                  name=device_type.name)
            connection.execute("""
                INSERT INTO device_types (id, name) VALUES (?, ?)
                ON CONFLICT(owner_id, id) DO UPDATE SET name=excluded.name
            """, (device_type.id, device_type.name))
            existing_keys = {
                row["capability_key"]
                for row in connection.execute(
                    "SELECT capability_key FROM own_device_capabilities WHERE device_type_id = ?",
                    (device_type.id,),
                )
            }
            new_keys = {capability.key for capability in device_type.capabilities}
            for key in existing_keys - new_keys:
                connection.execute(
                    "DELETE FROM device_capabilities WHERE owner_id = current_owner() AND device_type_id = ? AND capability_key = ?",
                    (device_type.id, key),
                )
            for capability in device_type.capabilities:
                constraints: dict = {}
                if capability.minimum is not None:
                    constraints["min"] = capability.minimum
                if capability.maximum is not None:
                    constraints["max"] = capability.maximum
                if capability.options is not None:
                    constraints["options"] = capability.options
                connection.execute("""
                    INSERT INTO device_capabilities
                        (device_type_id, capability_key, value_type, writable, unit,
                         constraints_json, default_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(owner_id, device_type_id, capability_key) DO UPDATE SET
                        value_type=excluded.value_type, writable=excluded.writable,
                        unit=excluded.unit, constraints_json=excluded.constraints_json,
                        default_json=excluded.default_json
                """, (
                    device_type.id, capability.key, capability.value_type,
                    1 if capability.writable else 0, capability.unit,
                    json.dumps(constraints, ensure_ascii=False),
                    json.dumps(capability.default_value, ensure_ascii=False),
                ))
            defaults = {capability.key: capability.default_value
                        for capability in device_type.capabilities}
            now = datetime.now(UTC).isoformat(timespec="milliseconds")
            devices = connection.execute("""
                SELECT id, state_json FROM own_devices
                WHERE device_type_id = ? AND archived_at IS NULL
            """, (device_type.id,)).fetchall()
            for device in devices:
                state = json.loads(device["state_json"])
                changed = False
                for key, default in defaults.items():
                    if key not in state:
                        state[key] = default
                        changed = True
                if changed:
                    connection.execute("""
                        UPDATE devices SET state_json = ?, version = version + 1, updated_at = ?
                        WHERE owner_id = current_owner() AND id = ?
                    """, (json.dumps(state, ensure_ascii=False), now, device["id"]))

    def element_exists(self, element_id: str) -> bool:
        with closing(self._database.connect()) as connection:
            return connection.execute(
                "SELECT 1 FROM own_items WHERE id = ?", (element_id,)
            ).fetchone() is not None

    def item_exists(self, item_id: str) -> bool:
        return self.element_exists(item_id)

    def item_locations(self, connection: Connection | None = None) -> dict[str, tuple[str, str | None]]:
        if connection is None:
            with closing(self._database.connect()) as own:
                return self.item_locations(own)
        row = connection.execute("SELECT layout_json FROM own_homes").fetchone()
        if row is None:
            return {}
        # 每台设备确认时仍在当前事务读取户型，只有内容完全相同时复用索引。
        cached = self._location_cache
        if cached and cached[0] == row["layout_json"]:
            return cached[1].copy()
        snapshot = SnapshotHome.model_validate_json(row["layout_json"])
        locations: dict[str, tuple[str, str | None]] = {}
        for floor in snapshot.floors:
            for item in floor.items:
                locations[item.id] = (floor.id, item.room_id)
            for doorway in floor.doorways:
                locations[doorway.id] = (
                    floor.id, doorway.room_ids[0] if doorway.room_ids else None)
            for window in floor.windows:
                locations[window.id] = (floor.id, window.room_id)
        self._location_cache = (row["layout_json"], locations.copy())
        return locations
