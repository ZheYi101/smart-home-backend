from __future__ import annotations

import json
from uuid import uuid4

from app.domain.devices import utc_now
from app.domain.environment import (
    AutomationRun, EnvironmentHistoryEntry, EnvironmentSample, RoomAutomation, TemperatureSession,
)
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.sqlite import SQLiteDatabase

SAMPLE_QUERY = """
    SELECT id, room_id, observed_at, indoor_c, outdoor_c, humidity_percent,
           illuminance_lux, occupied, source, season
    FROM own_environment_samples
"""

SESSION_QUERY = """
    SELECT ts.id, ts.device_id, ts.run_id, ts.room_id, ts.mode, ts.target_c,
           ts.calculation_json, ts.started_at, ts.ended_at,
           i.name AS device_name, r.name AS room_name
    FROM own_temperature_sessions AS ts
    JOIN own_devices AS d ON d.id = ts.device_id
    JOIN own_items AS i ON i.id = d.item_id
    JOIN own_rooms AS r ON r.id = ts.room_id
"""


class SQLiteEnvironmentRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def rooms(self) -> list[tuple[str, str]]:
        with self._database.session() as connection:
            rows = connection.execute(
                "SELECT id, name FROM own_rooms WHERE archived_at IS NULL ORDER BY name, id"
            ).fetchall()
            return [(row["id"], row["name"]) for row in rows]

    def room_exists(self, room_id: str) -> bool:
        with self._database.session() as connection:
            return connection.execute(
                "SELECT 1 FROM own_rooms WHERE id = ? AND archived_at IS NULL", (room_id,),
            ).fetchone() is not None

    def latest_for_room(self, room_id: str) -> EnvironmentSample | None:
        with self._database.session() as connection:
            row = connection.execute(
                SAMPLE_QUERY + " WHERE room_id = ? ORDER BY observed_at DESC, id DESC LIMIT 1",
                (room_id,),
            ).fetchone()
            return None if row is None else _sample(row)

    def latest_environment(self) -> list[tuple[str, str, RoomAutomation, EnvironmentSample | None, AutomationRun | None]]:
        # 一次读事务取每间房的最新样本，房间多时也不用反复打开数据库。
        with self._database.session() as connection:
            rows = connection.execute("""
                SELECT r.id AS room_key, r.name, r.automation_json, s.*,
                       json_extract(s.automation_runs_json, '$[#-1]') AS last_run
                FROM own_rooms AS r
                LEFT JOIN own_environment_samples AS s ON s.id = (
                    SELECT id FROM own_environment_samples WHERE room_id = r.id
                    ORDER BY observed_at DESC, id DESC LIMIT 1
                )
                WHERE r.archived_at IS NULL ORDER BY r.name, r.id
            """)
            return [(
                row["room_key"], row["name"], RoomAutomation.model_validate_json(row["automation_json"]),
                _sample(row) if row["id"] is not None else None,
                AutomationRun.model_validate_json(row["last_run"]) if row["last_run"] else None,
            ) for row in rows]

    def settings(self, room_id: str) -> RoomAutomation | None:
        with self._database.session() as connection:
            row = connection.execute("""
                SELECT automation_json FROM own_rooms WHERE id = ? AND archived_at IS NULL
            """, (room_id,)).fetchone()
            return RoomAutomation.model_validate_json(row[0]) if row else None

    def set_settings(self, room_id: str, settings: RoomAutomation) -> RoomAutomation | None:
        updated = settings.model_copy(update={"version": settings.version + 1})
        with self._database.session() as connection, connection:
            saved = connection.execute("""
                UPDATE rooms SET automation_json = ?
                WHERE owner_id = current_owner() AND id = ? AND archived_at IS NULL
                  AND COALESCE(json_extract(automation_json, '$.version'), 0) = ?
            """, (updated.model_dump_json(by_alias=True), room_id, settings.version))
            return updated if saved.rowcount else None

    def history(self, room_id: str, limit: int) -> list[EnvironmentHistoryEntry]:
        with self._database.session() as connection:
            rows = connection.execute("""
                SELECT * FROM own_environment_samples
                WHERE room_id = ? ORDER BY observed_at DESC, id DESC LIMIT ?
            """, (room_id, limit))
            return [EnvironmentHistoryEntry(
                **_sample(row).model_dump(), runs=json.loads(row["automation_runs_json"]),
            ) for row in rows]

    def record_run(self, room_id: str, sample_id: int, run: AutomationRun) -> None:
        # 恢复接管或修改规则时保留原采样时间，避免将过期读数重新标成新鲜。
        with self._database.session() as connection, connection:
            connection.execute("""
                UPDATE environment_samples SET automation_runs_json = json_insert(
                    automation_runs_json, '$[#]', json(?)
                ) WHERE owner_id = current_owner() AND room_id = ? AND id = ?
            """, (run.model_dump_json(by_alias=True), room_id, sample_id))

    def add_sample(
        self,
        room_id: str,
        indoor_temperature: float,
        outdoor_temperature: float,
        humidity_percent: float,
        season: str | None,
        source: str,
        *,
        illuminance_lux: float | None = None,
        occupied: bool | None = None,
    ) -> EnvironmentSample:
        observed_at = utc_now()
        with self._database.session() as connection, connection:
            inserted = connection.execute("""
                INSERT INTO environment_samples
                    (room_id, observed_at, indoor_c, outdoor_c, humidity_percent, source, season,
                     illuminance_lux, occupied)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                room_id, observed_at, indoor_temperature, outdoor_temperature,
                humidity_percent, source, season, illuminance_lux, occupied,
            ))
        return EnvironmentSample(
            sample_id=inserted.lastrowid,
            illuminance_lux=illuminance_lux,
            occupied=occupied,
            room_id=room_id,
            observed_at=observed_at,
            indoor_temperature=indoor_temperature,
            outdoor_temperature=outdoor_temperature,
            humidity_percent=humidity_percent,
            season=season,
            source=source,
        )

    def create_session(
        self,
        device_id: str,
        run_id: str,
        room_id: str,
        mode: str,
        target_c: float,
        calculation: dict[str, object],
    ) -> TemperatureSession | None:
        session_id = uuid4().hex
        with self._database.session() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            device = connection.execute(
                "SELECT item_id FROM own_devices WHERE id = ? AND archived_at IS NULL", (device_id,),
            ).fetchone()
            locations = SQLiteLayoutRepository(self._database).item_locations(connection)
            if device is None or locations.get(device["item_id"], (None, None))[1] != room_id:
                return None
            connection.execute("""
                INSERT INTO temperature_sessions
                    (id, device_id, run_id, room_id, mode, target_c, calculation_json, started_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session_id, device_id, run_id, room_id, mode, target_c,
                json.dumps(calculation, ensure_ascii=False), utc_now(),
            ))
            session = self._session_with(connection, session_id)
            if session is None:
                raise RuntimeError("温控会话写入后未找到记录")
            return session

    def active_session_for_device(self, device_id: str) -> TemperatureSession | None:
        with self._database.session() as connection:
            row = connection.execute(
                SESSION_QUERY + " WHERE ts.device_id = ? AND ts.ended_at IS NULL",
                (device_id,),
            ).fetchone()
            return None if row is None else _session(row)

    def active_sessions(self, room_id: str | None = None) -> list[TemperatureSession]:
        query = SESSION_QUERY + " WHERE ts.ended_at IS NULL"
        parameters: list[object] = []
        if room_id is not None:
            query += " AND ts.room_id = ?"
            parameters.append(room_id)
        query += " ORDER BY ts.started_at, ts.id"
        with self._database.session() as connection:
            return [_session(row) for row in connection.execute(query, parameters)]

    def end_session_for_device(self, device_id: str, reason: str | None = None) -> bool:
        with self._database.session() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("""
                SELECT id, calculation_json FROM own_temperature_sessions
                WHERE device_id = ? AND ended_at IS NULL
            """, (device_id,)).fetchone()
            if row is None:
                return False
            calculation = json.loads(row["calculation_json"])
            if reason:
                calculation["endReason"] = reason
            connection.execute("""
                UPDATE temperature_sessions SET ended_at = ?, calculation_json = ?
                WHERE owner_id = current_owner() AND id = ?
            """, (utc_now(), json.dumps(calculation, ensure_ascii=False), row["id"]))
            return True

    def update_session_decision(
        self, session_id: str, decision: dict[str, object],
    ) -> TemperatureSession | None:
        with self._database.session() as connection, connection:
            updated = connection.execute("""
                UPDATE temperature_sessions
                SET calculation_json = json_set(calculation_json, '$.lastDecision', json(?))
                WHERE owner_id = current_owner() AND id = ? AND ended_at IS NULL
            """, (json.dumps(decision, ensure_ascii=False), session_id))
            return self._session_with(connection, session_id) if updated.rowcount else None

    def _session_with(self, connection, session_id: str) -> TemperatureSession | None:
        row = connection.execute(SESSION_QUERY + " WHERE ts.id = ?", (session_id,)).fetchone()
        return None if row is None else _session(row)


def _sample(row) -> EnvironmentSample:
    return EnvironmentSample(
        sample_id=row["id"],
        illuminance_lux=row["illuminance_lux"],
        occupied=row["occupied"],
        room_id=row["room_id"],
        observed_at=row["observed_at"],
        indoor_temperature=row["indoor_c"],
        outdoor_temperature=row["outdoor_c"],
        humidity_percent=row["humidity_percent"],
        season=row["season"],
        source=row["source"],
    )


def _session(row) -> TemperatureSession:
    calculation = json.loads(row["calculation_json"])
    last_decision = calculation.pop("lastDecision", None)
    return TemperatureSession(
        id=row["id"],
        device_id=row["device_id"],
        device_name=row["device_name"],
        room_id=row["room_id"],
        room_name=row["room_name"],
        run_id=row["run_id"],
        mode=row["mode"],
        target_c=row["target_c"],
        calculation=calculation,
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        last_decision=last_decision,
    )
