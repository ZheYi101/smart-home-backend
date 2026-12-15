from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
import json
import sqlite3

from app.domain.devices import CommandRecord, DeviceError, DeviceSnapshot, HistoryEntry, utc_now
from app.persistence.sqlite import SQLiteDatabase

LocationIndex = Callable[[sqlite3.Connection], dict[str, tuple[str, str | None]]]

DEVICE_QUERY = """
    SELECT d.id AS device_id, d.item_id,
           d.device_type_id AS type_id, i.name, d.online, d.state_json,
           d.version, d.updated_at
    FROM own_devices AS d
    JOIN own_items AS i ON i.id = d.item_id
"""


def _snapshot(row, location: tuple[str, str | None] | None) -> DeviceSnapshot:
    floor_id, room_id = location if location is not None else ("", None)
    return DeviceSnapshot(
        device_id=row["device_id"],
        item_id=row["item_id"],
        floor_id=floor_id,
        room_id=room_id,
        type_id=row["type_id"],
        name=row["name"],
        online=bool(row["online"]),
        values=json.loads(row["state_json"]),
        version=row["version"],
        updated_at=row["updated_at"],
    )


class SQLiteDeviceRepository:
    def __init__(
        self,
        database: SQLiteDatabase,
        item_locations: LocationIndex | None = None,
    ) -> None:
        self._database = database
        self._item_locations = item_locations

    def _locations(self, connection: sqlite3.Connection) -> dict[str, tuple[str, str | None]]:
        return {} if self._item_locations is None else self._item_locations(connection)

    def list(
        self,
        floor_id: str | None = None,
        room_id: str | None = None,
        type_id: str | None = None,
    ) -> list[DeviceSnapshot]:
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN")
            snapshots = self._active(connection, self._locations(connection), type_id)
        if floor_id is not None:
            snapshots = [snapshot for snapshot in snapshots if snapshot.floor_id == floor_id]
        if room_id is not None:
            snapshots = [snapshot for snapshot in snapshots if snapshot.room_id == room_id]
        return snapshots

    @staticmethod
    def _active(
        connection: sqlite3.Connection,
        locations: dict[str, tuple[str, str | None]],
        type_id: str | None = None,
    ) -> list[DeviceSnapshot]:
        query = DEVICE_QUERY + " WHERE d.archived_at IS NULL AND i.archived_at IS NULL"
        parameters: list[object] = []
        if type_id is not None:
            query += " AND d.device_type_id = ?"
            parameters.append(type_id)
        query += " ORDER BY i.name, d.id"
        return [
            _snapshot(row, locations.get(row["item_id"]))
            for row in connection.execute(query, parameters)
        ]

    def preset_candidates(self) -> list[tuple[DeviceSnapshot, str | None]]:
        """在同一读事务内按户型顺序关联设备与房间用途，避免改名影响预设选取。"""
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN")
            locations = self._locations(connection)
            devices = self._active(connection, locations)
            room_types = dict(connection.execute(
                "SELECT id, room_type FROM own_rooms WHERE archived_at IS NULL"
            ))
        order = {item_id: index for index, item_id in enumerate(locations)}
        devices.sort(key=lambda device: order.get(device.item_id, len(order)))
        return [(device, room_types.get(device.room_id)) for device in devices]

    def get(self, device_id: str) -> DeviceSnapshot | None:
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN")
            return self._get_with(connection, device_id)

    def _get_with(self, connection, device_id: str) -> DeviceSnapshot | None:
        row = connection.execute(
            DEVICE_QUERY + " WHERE d.id = ? AND d.archived_at IS NULL AND i.archived_at IS NULL",
            (device_id,),
        ).fetchone()
        if row is None:
            return None
        return _snapshot(row, self._locations(connection).get(row["item_id"]))

    def capability(self, device_id: str, capability: str) -> dict | None:
        with closing(self._database.connect()) as connection:
            row = connection.execute("""
                SELECT dc.capability_key, dc.value_type, dc.writable, dc.unit,
                       dc.constraints_json, dc.default_json
                FROM own_devices AS d
                JOIN own_device_capabilities AS dc ON dc.device_type_id = d.device_type_id
                WHERE d.id = ? AND dc.capability_key = ?
            """, (device_id, capability)).fetchone()
            if row is None:
                return None
            constraints = json.loads(row["constraints_json"])
            return {
                "key": row["capability_key"],
                "value_type": row["value_type"],
                "writable": bool(row["writable"]),
                "unit": row["unit"],
                "minimum": constraints.get("min"),
                "maximum": constraints.get("max"),
                "options": constraints.get("options"),
                "default": json.loads(row["default_json"]),
            }

    def command(self, device_id: str, request_id: str) -> CommandRecord | None:
        with closing(self._database.connect()) as connection:
            return self._command_with(connection, device_id, request_id)

    @staticmethod
    def _command_with(connection, device_id: str, request_id: str) -> CommandRecord | None:
        row = connection.execute("""
            SELECT request_id, device_id, actor_id, source, capability_key, value_json, status, reason
            FROM own_device_commands WHERE device_id = ? AND request_id = ?
        """, (device_id, request_id)).fetchone()
        if row is None:
            return None
        return CommandRecord(
            actor_id=row["actor_id"],
            source=row["source"],
            request_id=row["request_id"],
            device_id=row["device_id"],
            capability=row["capability_key"],
            value=json.loads(row["value_json"]),
            status=row["status"],
            reason=row["reason"],
        )

    def manual_override(self, device_id: str, seconds: int) -> bool:
        """待确认或最近成功的手动操作优先于环境联动，重启后仍生效。"""
        with closing(self._database.connect()) as connection:
            row = connection.execute("""
                SELECT 1 FROM own_device_commands
                WHERE device_id = ? AND source = 'manual'
                  AND (status IN ('pending', 'running')
                       OR (status = 'succeeded' AND unixepoch(finished_at) >= unixepoch() - ?))
                LIMIT 1
            """, (device_id, seconds)).fetchone()
            return row is not None

    def create_command(
        self,
        device_id: str,
        request_id: str,
        capability: str,
        value: object,
        source: str = "manual",
        actor_id: str | None = None,
    ) -> tuple[CommandRecord, bool]:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute(
                "SELECT 1 FROM own_devices WHERE id = ? AND archived_at IS NULL", (device_id,),
            ).fetchone():
                raise DeviceError("DEVICE_NOT_FOUND", "设备已移除，请刷新布局", 404, deviceId=device_id)
            try:
                connection.execute("""
                    INSERT INTO device_commands
                        (device_id, request_id, actor_id, source, capability_key, value_json, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """, (device_id, request_id, actor_id, source, capability,
                      json.dumps(value, ensure_ascii=False), utc_now()))
            except sqlite3.IntegrityError:
                existing = self._command_with(connection, device_id, request_id)
                if existing is None:
                    raise
                return existing, False
            command = self._command_with(connection, device_id, request_id)
            if command is None:
                raise RuntimeError("命令写入后未找到记录")
            return command, True

    def set_command_status(
        self,
        device_id: str,
        request_id: str,
        status: str,
        reason: str | None = None,
    ) -> None:
        finished_at = utc_now() if status in ("succeeded", "failed", "timed_out") else None
        with closing(self._database.connect()) as connection, connection:
            connection.execute("""
                UPDATE device_commands SET status = ?, reason = ?, finished_at = ?
                WHERE owner_id = current_owner() AND device_id = ? AND request_id = ?
            """, (status, reason, finished_at, device_id, request_id))

    def apply_state(
        self,
        device_id: str,
        values: dict[str, object],
        command_request_id: str | None = None,
        expected_room_id: str | None = None,
    ) -> DeviceSnapshot:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT online, state_json, version FROM own_devices
                WHERE id = ? AND archived_at IS NULL
            """, (device_id,)).fetchone()
            if row is None:
                raise RuntimeError("设备不存在")
            if expected_room_id is not None:
                current = self._get_with(connection, device_id)
                if current is None or current.room_id != expected_room_id:
                    raise RuntimeError("设备所属房间已经改变，取消原房间的自动命令")
            state = json.loads(row["state_json"])
            state.update(values)
            version = row["version"] + 1
            now = utc_now()
            connection.execute("""
                UPDATE devices SET state_json = ?, version = ?, updated_at = ?
                WHERE owner_id = current_owner() AND id = ?
            """, (json.dumps(state, ensure_ascii=False), version, now, device_id))
            connection.execute("""
                INSERT INTO device_state_history
                    (device_id, version, observed_at, online, state_json, command_request_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (device_id, version, now, row["online"],
                  json.dumps(state, ensure_ascii=False), command_request_id))
            snapshot = self._get_with(connection, device_id)
            if snapshot is None:
                raise RuntimeError("设备状态写入后未找到设备")
            return snapshot

    def set_online(self, device_id: str, online: bool) -> DeviceSnapshot:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT online, state_json, version FROM own_devices
                WHERE id = ? AND archived_at IS NULL
            """, (device_id,)).fetchone()
            if row is None:
                raise RuntimeError("设备不存在")
            if bool(row["online"]) == online:
                snapshot = self._get_with(connection, device_id)
                if snapshot is None:
                    raise RuntimeError("设备不存在")
                return snapshot
            version = row["version"] + 1
            now = utc_now()
            connection.execute("""
                UPDATE devices SET online = ?, version = ?, updated_at = ?
                WHERE owner_id = current_owner() AND id = ?
            """, (1 if online else 0, version, now, device_id))
            connection.execute("""
                INSERT INTO device_state_history
                    (device_id, version, observed_at, online, state_json, command_request_id)
                VALUES (?, ?, ?, ?, ?, NULL)
            """, (device_id, version, now, 1 if online else 0, row["state_json"]))
            snapshot = self._get_with(connection, device_id)
            if snapshot is None:
                raise RuntimeError("设备不存在")
            return snapshot

    def history(
        self,
        device_id: str,
        from_iso: str | None = None,
        to_iso: str | None = None,
        limit: int = 50,
    ) -> list[HistoryEntry]:
        query = """
            SELECT version, observed_at, online, state_json
            FROM own_device_state_history WHERE device_id = ?
        """
        parameters: list[object] = [device_id]
        if from_iso is not None:
            query += " AND observed_at >= ?"
            parameters.append(from_iso)
        if to_iso is not None:
            query += " AND observed_at <= ?"
            parameters.append(to_iso)
        query += " ORDER BY version DESC LIMIT ?"
        parameters.append(limit)
        with closing(self._database.connect()) as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [
            HistoryEntry(
                version=row["version"],
                observed_at=row["observed_at"],
                online=bool(row["online"]),
                values=json.loads(row["state_json"]),
            )
            for row in reversed(rows)
        ]

    def recover_interrupted_commands(self) -> int:
        with closing(self._database.connect()) as connection, connection:
            cursor = connection.execute("""
                UPDATE device_commands
                SET status = 'failed', reason = '服务重启中断', finished_at = ?
                WHERE owner_id = current_owner() AND status IN ('pending', 'running')
            """, (utc_now(),))
            return cursor.rowcount
