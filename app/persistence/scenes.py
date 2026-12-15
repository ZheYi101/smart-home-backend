from __future__ import annotations

from collections.abc import Callable
from contextlib import closing
import json
import sqlite3
from uuid import uuid4

from app.domain.devices import utc_now
from app.domain.scenes import (
    Scene,
    SceneAction,
    SceneConditions,
    SceneError,
    SceneRun,
    SceneRunStep,
    SceneStepStatus,
)
from app.persistence.sqlite import SQLiteDatabase

Locations = dict[str, tuple[str, str | None]]
LocationIndex = Callable[[sqlite3.Connection], Locations]

SCENE_QUERY = """
    SELECT id, kind, name, enabled, conditions_json, updated_at, use_default_actions
    FROM own_scenes
"""

ACTION_QUERY = """
    SELECT sa.scene_id, sa.position, sa.action_type, sa.device_id,
           d.item_id, i.name AS device_name, sa.capability_key,
           sa.parameters_json, sa.delay_ms
    FROM own_scene_actions AS sa
    JOIN own_devices AS d ON d.id = sa.device_id
    JOIN own_items AS i ON i.id = d.item_id
"""

RUN_QUERY = """
    SELECT r.id, r.scene_id, r.request_id, r.actor_id, r.status, r.version, r.context_json,
           r.reason, r.created_at, r.finished_at,
           coalesce(json_extract(r.config_snapshot_json, '$.name'), s.name) AS scene_name,
           s.kind AS scene_kind
    FROM own_scene_runs AS r
    JOIN own_scenes AS s ON s.id = r.scene_id
"""


class SQLiteSceneRepository:
    def __init__(
        self,
        database: SQLiteDatabase,
        item_locations: LocationIndex | None = None,
    ) -> None:
        self._database = database
        self._item_locations = item_locations

    def _locations(self, connection: sqlite3.Connection) -> Locations:
        return {} if self._item_locations is None else self._item_locations(connection)

    def list_scenes(self) -> list[Scene]:
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN")
            rows = connection.execute(
                SCENE_QUERY + """
                ORDER BY CASE kind WHEN 'home' THEN 0 WHEN 'away' THEN 1 WHEN 'sleep' THEN 2 ELSE 3 END,
                         name COLLATE NOCASE, id
                """
            ).fetchall()
            locations = self._locations(connection)
            return [self._scene_with(connection, row, locations) for row in rows]

    def get_scene(self, scene_id: str) -> Scene | None:
        with closing(self._database.connect()) as connection:
            connection.execute("BEGIN")
            return self._get_scene_with(connection, scene_id)

    def _get_scene_with(self, connection, scene_id: str) -> Scene | None:
        row = connection.execute(SCENE_QUERY + " WHERE id = ?", (scene_id,)).fetchone()
        return None if row is None else self._scene_with(connection, row)

    def _require_scene_with(self, connection, scene_id: str) -> Scene:
        scene = self._get_scene_with(connection, scene_id)
        if scene is None:
            raise KeyError(scene_id)
        return scene

    def _scene_with(self, connection, row, locations: Locations | None = None) -> Scene:
        actions = connection.execute(
            ACTION_QUERY + " WHERE sa.scene_id = ? ORDER BY sa.position",
            (row["id"],),
        ).fetchall()
        if locations is None:
            locations = self._locations(connection)
        return Scene(
            id=row["id"],
            kind=row["kind"],
            name=row["name"],
            enabled=bool(row["enabled"]),
            conditions=SceneConditions.model_validate(json.loads(row["conditions_json"])),
            actions=[
                _action(action, locations.get(action["item_id"], (None, None))[1])
                for action in actions
            ],
            updated_at=row["updated_at"],
            use_default_actions=bool(row["use_default_actions"]),
        )

    def create_scene(
        self,
        name: str,
        enabled: bool,
        conditions: SceneConditions,
        actions: list[SceneAction],
    ) -> Scene:
        scene_id = uuid4().hex
        with closing(self._database.connect()) as connection, connection:
            connection.execute("""
                INSERT INTO scenes (id, kind, name, enabled, conditions_json, updated_at)
                VALUES (?, 'custom', ?, ?, ?, ?)
            """, (scene_id, name, enabled, conditions.model_dump_json(by_alias=True), utc_now()))
            self._insert_actions(connection, scene_id, actions)
            return self._require_scene_with(connection, scene_id)

    def save_scene(
        self,
        scene_id: str,
        enabled: bool,
        conditions: SceneConditions,
        actions: list[SceneAction],
        *,
        name: str | None = None,
    ) -> Scene:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute("""
                UPDATE scenes SET name = coalesce(?, name), enabled = ?, conditions_json = ?,
                                  updated_at = ?, use_default_actions = 0
                WHERE owner_id = current_owner() AND id = ?
            """, (
                name,
                enabled,
                conditions.model_dump_json(by_alias=True),
                utc_now(),
                scene_id,
            ))
            if updated.rowcount == 0:
                raise KeyError(scene_id)
            connection.execute("DELETE FROM scene_actions WHERE owner_id = current_owner() AND scene_id = ?", (scene_id,))
            self._insert_actions(connection, scene_id, actions)
            return self._require_scene_with(connection, scene_id)

    def seed_preset_actions(self, scene_id: str, actions: list[SceneAction]) -> Scene:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            updated = connection.execute("""
                UPDATE scenes SET updated_at = ?
                WHERE owner_id = current_owner() AND id = ? AND use_default_actions = 1
                  AND NOT EXISTS (SELECT 1 FROM own_scene_actions WHERE owner_id = current_owner() AND scene_id = ?)
            """, (utc_now(), scene_id, scene_id))
            if updated.rowcount:
                self._insert_actions(connection, scene_id, actions)
            return self._require_scene_with(connection, scene_id)

    @staticmethod
    def _insert_actions(connection: sqlite3.Connection, scene_id: str, actions: list[SceneAction]) -> None:
        for position, action in enumerate(actions):
            if not connection.execute(
                "SELECT 1 FROM own_devices WHERE id = ? AND archived_at IS NULL", (action.device_id,),
            ).fetchone():
                raise SceneError("DEVICE_NOT_FOUND", "场景设备已移除，请重新选择", 409, deviceId=action.device_id)
            parameters = dict(action.parameters)
            if action.action_type == "device_command":
                parameters["value"] = action.value
            connection.execute("""
                INSERT INTO scene_actions
                    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                scene_id, position, action.action_type, action.device_id, action.capability,
                action.delay_ms, json.dumps(parameters, ensure_ascii=False),
            ))

    def create_run(
        self,
        scene: Scene,
        request_id: str,
        context: dict[str, object],
        actions: list[SceneAction],
        actor_id: str = "system-demo",
    ) -> tuple[SceneRun, bool]:
        run_id = uuid4().hex
        snapshot = {
            "sceneId": scene.id,
            "kind": scene.kind,
            "name": scene.name,
            "conditions": scene.conditions.model_dump(by_alias=True),
            "actions": [action.model_dump(by_alias=True) for action in actions],
        }
        with closing(self._database.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            replay = self._run_for_request_with(connection, scene.id, request_id)
            if replay is not None:
                return replay, False
            # 从校验到入队之间，另一个窗口可能已归档楼层或修改场景。
            current = self._get_scene_with(connection, scene.id)
            if not current or not current.enabled or current.updated_at != scene.updated_at or current.actions != actions:
                raise SceneError("SCENE_CHANGED", "场景或设备已变化，请刷新后再执行", 409, sceneId=scene.id)
            try:
                connection.execute("""
                    INSERT INTO scene_runs
                        (id, scene_id, request_id, actor_id, status, version,
                         config_snapshot_json, context_json, created_at)
                    VALUES (?, ?, ?, ?, 'pending', 0, ?, ?, ?)
                """, (
                    run_id,
                    scene.id,
                    request_id,
                    actor_id,
                    json.dumps(snapshot, ensure_ascii=False),
                    json.dumps(context, ensure_ascii=False),
                    utc_now(),
                ))
            except sqlite3.IntegrityError:
                existing = self._run_for_request_with(connection, scene.id, request_id)
                if existing is None:
                    raise
                return existing, False
            for position, action in enumerate(actions):
                details = {
                    "actionType": action.action_type,
                    "deviceId": action.device_id,
                    "deviceName": action.device_name,
                    "roomId": action.room_id,
                    "capability": action.capability,
                    "value": action.value,
                    "delayMs": action.delay_ms,
                    "parameters": action.parameters,
                }
                connection.execute("""
                    INSERT INTO scene_run_steps
                        (run_id, position, status, details_json)
                    VALUES (?, ?, 'pending', ?)
                """, (run_id, position, json.dumps(details, ensure_ascii=False)))
            run = self._run_with(connection, run_id)
            if run is None:
                raise RuntimeError("场景运行写入后未找到记录")
            return run, True

    def run_for_request(self, scene_id: str, request_id: str) -> SceneRun | None:
        with closing(self._database.connect()) as connection:
            return self._run_for_request_with(connection, scene_id, request_id)

    def _run_for_request_with(self, connection, scene_id: str, request_id: str) -> SceneRun | None:
        row = connection.execute(
            RUN_QUERY + " WHERE r.scene_id = ? AND r.request_id = ?",
            (scene_id, request_id),
        ).fetchone()
        if row is None:
            return None
        steps = connection.execute("""
            SELECT position, status, reason, details_json, finished_at
            FROM own_scene_run_steps WHERE run_id = ? ORDER BY position
        """, (row["id"],)).fetchall()
        return self._run_from(row, steps)

    def get_run(self, run_id: str) -> SceneRun | None:
        with closing(self._database.connect()) as connection:
            return self._run_with(connection, run_id)

    def _run_with(self, connection, run_id: str) -> SceneRun | None:
        row = connection.execute(RUN_QUERY + " WHERE r.id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        steps = connection.execute("""
            SELECT position, status, reason, details_json, finished_at
            FROM own_scene_run_steps WHERE run_id = ? ORDER BY position
        """, (run_id,)).fetchall()
        return self._run_from(row, steps)

    def list_runs(self, scene_id: str, limit: int = 10) -> list[SceneRun]:
        with closing(self._database.connect()) as connection:
            rows = connection.execute(
                RUN_QUERY + " WHERE r.scene_id = ? ORDER BY r.created_at DESC, r.id DESC LIMIT ?",
                (scene_id, limit),
            ).fetchall()
            return [self._run_with(connection, row["id"]) for row in rows if row is not None]

    @staticmethod
    def _run_from(row, steps=None) -> SceneRun:
        return SceneRun(
            actor_id=row["actor_id"],
            id=row["id"],
            scene_id=row["scene_id"],
            scene_name=row["scene_name"],
            scene_kind=row["scene_kind"],
            status=row["status"],
            version=row["version"],
            context=json.loads(row["context_json"]),
            reason=row["reason"],
            steps=[_step(step) for step in (steps or [])],
            created_at=row["created_at"],
            finished_at=row["finished_at"],
        )

    def set_run_status(
        self,
        run_id: str,
        status: str,
        reason: str | None = None,
        finished: bool = False,
    ) -> SceneRun | None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("""
                UPDATE scene_runs
                SET status = ?, reason = ?, finished_at = CASE WHEN ? THEN ? ELSE finished_at END,
                    version = version + 1
                WHERE owner_id = current_owner() AND id = ?
            """, (status, reason, 1 if finished else 0, utc_now(), run_id))
            return self._run_with(connection, run_id)

    def start_step(self, run_id: str, position: int) -> SceneRun | None:
        with closing(self._database.connect()) as connection, connection:
            connection.execute("""
                UPDATE scene_run_steps SET status = 'running', reason = NULL, finished_at = NULL
                WHERE owner_id = current_owner() AND run_id = ? AND position = ?
            """, (run_id, position))
            connection.execute(
                "UPDATE scene_runs SET version = version + 1 WHERE owner_id = current_owner() AND id = ?", (run_id,),
            )
            return self._run_with(connection, run_id)

    def finish_step(
        self,
        run_id: str,
        position: int,
        status: SceneStepStatus,
        reason: str | None = None,
        details: dict[str, object] | None = None,
    ) -> SceneRun | None:
        with closing(self._database.connect()) as connection, connection:
            row = connection.execute("""
                SELECT details_json FROM own_scene_run_steps WHERE run_id = ? AND position = ?
            """, (run_id, position)).fetchone()
            current = json.loads(row["details_json"]) if row is not None else {}
            if details:
                current.update(details)
            connection.execute("""
                UPDATE scene_run_steps
                SET status = ?, reason = ?, details_json = ?, finished_at = ?
                WHERE owner_id = current_owner() AND run_id = ? AND position = ?
            """, (
                status,
                reason,
                json.dumps(current, ensure_ascii=False),
                utc_now(),
                run_id,
                position,
            ))
            connection.execute(
                "UPDATE scene_runs SET version = version + 1 WHERE owner_id = current_owner() AND id = ?", (run_id,),
            )
            return self._run_with(connection, run_id)

    def recover_interrupted_runs(self) -> int:
        now = utc_now()
        with closing(self._database.connect()) as connection, connection:
            connection.execute("""
                UPDATE scene_run_steps
                SET status = 'failed', reason = '服务重启中断', finished_at = ?
                WHERE owner_id = current_owner() AND status = 'running'
                  AND run_id IN (SELECT id FROM own_scene_runs WHERE status IN ('pending', 'running'))
            """, (now,))
            connection.execute("""
                UPDATE scene_run_steps
                SET status = 'skipped', reason = '服务重启中断，未开始执行', finished_at = ?
                WHERE owner_id = current_owner() AND status = 'pending'
                  AND run_id IN (SELECT id FROM own_scene_runs WHERE status IN ('pending', 'running'))
            """, (now,))
            cursor = connection.execute("""
                UPDATE scene_runs
                SET status = 'failed', reason = '服务重启中断', finished_at = ?,
                    version = version + 1
                WHERE owner_id = current_owner() AND status IN ('pending', 'running')
            """, (now,))
            return cursor.rowcount


def _action(row, room_id: str | None) -> SceneAction:
    parameters = json.loads(row["parameters_json"])
    action_type = row["action_type"]
    return SceneAction(
        position=row["position"],
        action_type=action_type,
        device_id=row["device_id"],
        device_name=row["device_name"],
        room_id=room_id,
        capability=row["capability_key"],
        value=parameters.get("value") if action_type == "device_command" else None,
        delay_ms=row["delay_ms"],
        parameters=parameters,
    )


def _step(row) -> SceneRunStep:
    details = json.loads(row["details_json"])
    return SceneRunStep(
        position=row["position"],
        status=row["status"],
        action_type=details.get("actionType"),
        device_id=details.get("deviceId"),
        device_name=details.get("deviceName"),
        reason=row["reason"],
        details=details,
        finished_at=row["finished_at"],
    )
