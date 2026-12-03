from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
import json
from sqlite3 import Connection, Row
from uuid import uuid4

from app.application.layout import (
    DeviceCapability,
    DeviceType,
    DeviceTypeUsage,
    FloorLayout,
    FurnitureType,
    HomeLayout,
    Item,
    LayoutError,
    Point,
    Room,
    Wall,
)
from app.persistence.sqlite import SQLiteDatabase


def encode_boundary(points: list[Point]) -> str:
    return json.dumps([point.model_dump(by_alias=True) for point in points], separators=(",", ":"))


class SQLiteLayoutRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def read(self) -> HomeLayout | None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN")
            return self._read(connection)

    def update(self, change: Callable[[HomeLayout | None], HomeLayout]) -> HomeLayout:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = self._read(connection)
            updated = change(previous)
            self._save(connection, previous, updated)
            saved = self._read(connection)
            if saved is None:
                raise RuntimeError("布局保存后未找到房屋")
            return saved

    def furniture_types(self) -> list[FurnitureType]:
        with closing(self._database.connect()) as connection:
            rows = connection.execute("""
                SELECT id, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
                       config_schema_json, device_type_id
                FROM furniture_types ORDER BY category, name, id
            """)
            return [self._furniture_type(row) for row in rows]

    @staticmethod
    def _furniture_type(row: Row) -> FurnitureType:
        return FurnitureType(
            id=row["id"],
            name=row["name"],
            category=row["category"],
            width_cm=row["width_cm"],
            depth_cm=row["depth_cm"],
            height_cm=row["height_cm"],
            icon_ref=row["icon_ref"],
            image_ref=row["image_ref"],
            config_schema=json.loads(row["config_schema_json"]),
            device_type_id=row["device_type_id"],
        )

    def furniture_type(self, type_id: str) -> FurnitureType | None:
        with closing(self._database.connect()) as connection:
            row = connection.execute("""
                SELECT id, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
                       config_schema_json, device_type_id
                FROM furniture_types WHERE id = ?
            """, (type_id,)).fetchone()
            return None if row is None else self._furniture_type(row)

    def save_furniture_type(self, furniture_type: FurnitureType) -> None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            conflict = connection.execute(
                "SELECT id FROM furniture_types WHERE name = ? AND id <> ?",
                (furniture_type.name, furniture_type.id),
            ).fetchone()
            if conflict is not None:
                raise LayoutError("FURNITURE_TYPE_NAME_EXISTS", "家具模板名称已存在", 409,
                                  name=furniture_type.name)
            if furniture_type.device_type_id is not None:
                device_type = connection.execute(
                    "SELECT 1 FROM device_types WHERE id = ?", (furniture_type.device_type_id,)
                ).fetchone()
                if device_type is None:
                    raise LayoutError("UNKNOWN_DEVICE_TYPE", "设备类型不存在", 422,
                                      typeId=furniture_type.device_type_id)
            existing = connection.execute(
                "SELECT device_type_id FROM furniture_types WHERE id = ?", (furniture_type.id,)
            ).fetchone()
            if existing is not None and existing["device_type_id"] != furniture_type.device_type_id:
                used = connection.execute("""
                    SELECT 1 FROM items WHERE furniture_type_id = ? AND archived_at IS NULL LIMIT 1
                """, (furniture_type.id,)).fetchone()
                if used is not None:
                    raise LayoutError("FURNITURE_TYPE_IN_USE", "已有物品使用该模板，不能修改设备类型",
                                      409, typeId=furniture_type.id)
            connection.execute("""
                INSERT INTO furniture_types
                    (id, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
                     config_schema_json, device_type_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, category=excluded.category,
                    width_cm=excluded.width_cm, depth_cm=excluded.depth_cm, height_cm=excluded.height_cm,
                    icon_ref=excluded.icon_ref, image_ref=excluded.image_ref,
                    config_schema_json=excluded.config_schema_json, device_type_id=excluded.device_type_id
            """, (
                furniture_type.id, furniture_type.name, furniture_type.category,
                furniture_type.width_cm, furniture_type.depth_cm, furniture_type.height_cm,
                furniture_type.icon_ref, furniture_type.image_ref,
                furniture_type.config_schema.model_dump_json(by_alias=True, exclude_none=True),
                furniture_type.device_type_id,
            ))

    def device_types(self) -> list[DeviceType]:
        with closing(self._database.connect()) as connection:
            rows = connection.execute("""
                SELECT dt.id AS device_type_id, dt.name AS device_name,
                       dc.capability_key, dc.value_type, dc.writable, dc.unit,
                       dc.constraints_json, dc.default_json
                FROM device_types AS dt
                LEFT JOIN device_capabilities AS dc ON dc.device_type_id = dt.id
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
                "SELECT id, name FROM device_types WHERE id = ?", (type_id,)
            ).fetchone()
            if type_row is None:
                return None
            rows = connection.execute("""
                SELECT device_type_id, capability_key, value_type, writable, unit,
                       constraints_json, default_json
                FROM device_capabilities WHERE device_type_id = ? ORDER BY capability_key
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
                    SELECT state_json FROM devices
                    WHERE device_type_id = ? AND archived_at IS NULL
                """, (type_id,))
            ]
            scene_keys = [
                row["capability_key"]
                for row in connection.execute("""
                    SELECT DISTINCT sa.capability_key
                    FROM scene_actions AS sa
                    JOIN devices AS d ON d.id = sa.device_id
                    WHERE d.device_type_id = ? AND sa.capability_key IS NOT NULL
                """, (type_id,))
            ]
            return DeviceTypeUsage(states=states, scene_keys=scene_keys)

    def save_device_type(self, device_type: DeviceType) -> None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            conflict = connection.execute(
                "SELECT id FROM device_types WHERE name = ? AND id <> ?",
                (device_type.name, device_type.id),
            ).fetchone()
            if conflict is not None:
                raise LayoutError("DEVICE_TYPE_NAME_EXISTS", "设备类型名称已存在", 409,
                                  name=device_type.name)
            connection.execute("""
                INSERT INTO device_types (id, name) VALUES (?, ?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name
            """, (device_type.id, device_type.name))
            existing_keys = {
                row["capability_key"]
                for row in connection.execute(
                    "SELECT capability_key FROM device_capabilities WHERE device_type_id = ?",
                    (device_type.id,),
                )
            }
            new_keys = {capability.key for capability in device_type.capabilities}
            for key in existing_keys - new_keys:
                connection.execute(
                    "DELETE FROM device_capabilities WHERE device_type_id = ? AND capability_key = ?",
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
                    ON CONFLICT(device_type_id, capability_key) DO UPDATE SET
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
                SELECT id, state_json FROM devices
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
                        WHERE id = ?
                    """, (json.dumps(state, ensure_ascii=False), now, device["id"]))

    def item_exists(self, item_id: str) -> bool:
        with closing(self._database.connect()) as connection:
            return connection.execute(
                "SELECT 1 FROM items WHERE id = ?", (item_id,)
            ).fetchone() is not None

    def _read(self, connection: Connection) -> HomeLayout | None:
        home = connection.execute("SELECT * FROM homes").fetchone()
        if home is None:
            return None
        floors = connection.execute("SELECT * FROM floors WHERE home_id = ? ORDER BY level", (home["id"],))
        return HomeLayout(id=home["id"], name=home["name"], revision=home["revision"],
                          boundary=json.loads(home["boundary_json"]),
                          default_floor_height_cm=home["default_floor_height_cm"],
                          floors=[self._read_floor(connection, floor) for floor in floors])

    @staticmethod
    def _read_floor(connection: Connection, floor: Row) -> FloorLayout:
        key = (floor["id"],)
        rooms = connection.execute("""
            SELECT id, name, boundary_json FROM rooms WHERE floor_id = ? AND archived_at IS NULL ORDER BY id
        """, key)
        walls = connection.execute("""
            SELECT id, x1_cm, y1_cm, x2_cm, y2_cm, thickness_cm, height_cm FROM walls WHERE floor_id = ? ORDER BY id
        """, key)
        items = connection.execute("""
            SELECT i.id, i.room_id, i.furniture_type_id, i.name, i.x_cm, i.y_cm, i.z_cm, i.rotation_deg,
                   i.width_cm, i.depth_cm, i.height_cm, i.properties_json, d.id AS device_id
            FROM items AS i LEFT JOIN devices AS d ON d.item_id = i.id AND d.archived_at IS NULL
            WHERE i.floor_id = ? AND i.archived_at IS NULL ORDER BY i.id
        """, key)
        return FloorLayout(
            id=floor["id"], name=floor["name"], revision=floor["revision"], height_override_cm=floor["height_override_cm"],
            boundary_override=None if floor["boundary_json"] is None else json.loads(floor["boundary_json"]),
            rooms=[Room(id=row["id"], name=row["name"], boundary=json.loads(row["boundary_json"])) for row in rooms],
            walls=[Wall(**dict(row)) for row in walls],
            items=[Item(**{key: value for key, value in dict(row).items() if key != "properties_json"},
                        properties=json.loads(row["properties_json"])) for row in items],
        )

    def _save(self, connection: Connection, previous: HomeLayout | None, updated: HomeLayout) -> None:
        if previous is None or previous.revision != updated.revision:
            connection.execute("""
                INSERT INTO homes (id, name, boundary_json, default_floor_height_cm, revision) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, boundary_json=excluded.boundary_json,
                    default_floor_height_cm=excluded.default_floor_height_cm, revision=excluded.revision
            """, (updated.id, updated.name, encode_boundary(updated.boundary), updated.default_floor_height_cm,
                  updated.revision))

        now = datetime.now(UTC).isoformat(timespec="milliseconds")
        old_floors = {} if previous is None else {floor.id: floor for floor in previous.floors}
        for level, floor in enumerate(updated.floors):
            old = old_floors.get(floor.id)
            if old is not None and old.revision == floor.revision:
                continue
            boundary = None if floor.boundary_override is None else encode_boundary(floor.boundary_override)
            connection.execute("""
                INSERT INTO floors (id, home_id, level, name, boundary_json, height_override_cm, revision, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, boundary_json=excluded.boundary_json,
                    height_override_cm=excluded.height_override_cm, revision=excluded.revision, updated_at=excluded.updated_at
            """, (floor.id, updated.id, level, floor.name, boundary, floor.height_override_cm, floor.revision, now))
            self._save_contents(connection, old, floor, now)

    def _save_contents(self, connection: Connection, previous: FloorLayout | None, floor: FloorLayout, now: str) -> None:
        for table, records in (("rooms", floor.rooms), ("walls", floor.walls), ("items", floor.items)):
            for record in records:
                existing = connection.execute(f"SELECT floor_id FROM {table} WHERE id = ?", (record.id,)).fetchone()
                if existing is not None and existing["floor_id"] != floor.id:
                    raise LayoutError("ID_IN_OTHER_FLOOR", "对象标识已被其他楼层使用", 409,
                                      id=record.id, entity=table, floorId=floor.id)

        connection.executemany("""
            INSERT INTO rooms (id, floor_id, name, boundary_json) VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name, boundary_json=excluded.boundary_json, archived_at=NULL
        """, [(room.id, floor.id, room.name, encode_boundary(room.boundary)) for room in floor.rooms])
        connection.executemany("""
            INSERT INTO walls (id, floor_id, x1_cm, y1_cm, x2_cm, y2_cm, thickness_cm, height_cm)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET x1_cm=excluded.x1_cm, y1_cm=excluded.y1_cm, x2_cm=excluded.x2_cm,
                y2_cm=excluded.y2_cm, thickness_cm=excluded.thickness_cm, height_cm=excluded.height_cm
        """, [(wall.id, floor.id, wall.x1_cm, wall.y1_cm, wall.x2_cm, wall.y2_cm,
               wall.thickness_cm, wall.height_cm) for wall in floor.walls])
        for item in floor.items:
            self._save_item(connection, floor.id, item, now)

        if previous is None:
            return
        room_ids = {room.id for room in floor.rooms}
        wall_ids = {wall.id for wall in floor.walls}
        item_ids = {item.id for item in floor.items}
        for item in previous.items:
            if item.id not in item_ids:
                self._archive_item(connection, item, now)
        connection.executemany("DELETE FROM walls WHERE id = ?",
                               [(wall.id,) for wall in previous.walls if wall.id not in wall_ids])
        connection.executemany("UPDATE rooms SET archived_at = ? WHERE id = ?",
                               [(now, room.id) for room in previous.rooms if room.id not in room_ids])

    @staticmethod
    def _save_item(connection: Connection, floor_id: str, item: Item, now: str) -> None:
        template = connection.execute("SELECT device_type_id FROM furniture_types WHERE id = ?",
                                      (item.furniture_type_id,)).fetchone()
        if template is None:
            raise LayoutError("UNKNOWN_FURNITURE_TYPE", "家具模板不存在", itemId=item.id, typeId=item.furniture_type_id)
        device_type_id = template["device_type_id"]
        device = connection.execute("SELECT id, device_type_id FROM devices WHERE item_id = ?", (item.id,)).fetchone()
        if item.device_id is not None and (device is None or device["id"] != item.device_id):
            raise LayoutError("INVALID_DEVICE_BINDING", "物品的设备标识由服务端分配", itemId=item.id)
        if device is not None and device["device_type_id"] != device_type_id:
            raise LayoutError("DEVICE_TYPE_CONFLICT", "不能用布局保存更改已绑定设备的类型", 409, itemId=item.id)

        connection.execute("""
            INSERT INTO items (id, floor_id, room_id, furniture_type_id, name, x_cm, y_cm, z_cm, rotation_deg,
                width_cm, depth_cm, height_cm, properties_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET room_id=excluded.room_id, furniture_type_id=excluded.furniture_type_id,
                name=excluded.name, x_cm=excluded.x_cm, y_cm=excluded.y_cm, z_cm=excluded.z_cm,
                rotation_deg=excluded.rotation_deg, width_cm=excluded.width_cm, depth_cm=excluded.depth_cm,
                height_cm=excluded.height_cm, properties_json=excluded.properties_json, archived_at=NULL
        """, (item.id, floor_id, item.room_id, item.furniture_type_id, item.name, item.x_cm, item.y_cm, item.z_cm,
              item.rotation_deg, item.width_cm, item.depth_cm, item.height_cm, json.dumps(item.properties)))
        if device is not None:
            connection.execute("UPDATE devices SET archived_at = NULL WHERE id = ? AND archived_at IS NOT NULL", (device["id"],))
        elif device_type_id is not None:
            capabilities = connection.execute("""
                SELECT capability_key, default_json FROM device_capabilities WHERE device_type_id = ?
            """, (device_type_id,))
            state = {row["capability_key"]: json.loads(row["default_json"]) for row in capabilities}
            connection.execute("""
                INSERT INTO devices (id, item_id, device_type_id, online, state_json, updated_at)
                VALUES (?, ?, ?, 1, ?, ?)
            """, (uuid4().hex, item.id, device_type_id, json.dumps(state), now))

    @staticmethod
    def _archive_item(connection: Connection, item: Item, now: str) -> None:
        if item.device_id is not None:
            scene = connection.execute("SELECT scene_id FROM scene_actions WHERE device_id = ? LIMIT 1",
                                       (item.device_id,)).fetchone()
            pending = connection.execute("""
                SELECT request_id FROM device_commands WHERE device_id = ? AND status IN ('pending', 'running') LIMIT 1
            """, (item.device_id,)).fetchone()
            if scene is not None or pending is not None:
                raise LayoutError("DEVICE_IN_USE", "请先解除场景引用并等待设备命令结束", 409, itemId=item.id)
            connection.execute("UPDATE devices SET archived_at = ? WHERE id = ?", (now, item.device_id))
        connection.execute("UPDATE items SET archived_at = ? WHERE id = ?", (now, item.id))
