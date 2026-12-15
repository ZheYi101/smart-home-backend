"""在保存整屋的同一个 SQLite 事务中重新核对归档范围并处理跨表引用。"""
from dataclasses import dataclass
from hashlib import sha256
import json
from sqlite3 import Connection

from app.application.layout import ArchiveImpact, HomeLayout, LayoutError


@dataclass
class ArchivePlan:
    impact: ArchiveImpact
    actions: list[dict]
    device_floors: dict[str, str]


def inspect_archive(db: Connection, home: HomeLayout, ids: set[str]) -> ArchivePlan:
    floors = [floor for floor in home.floors if floor.id in ids]
    if not floors or len(floors) != len(ids):
        raise LayoutError("FLOOR_NOT_FOUND", "待归档的楼层已不存在，请重新查看楼层列表", 404)
    if len(floors) == len(home.floors):
        raise LayoutError("LAST_FLOOR", "请至少保留一个已保存的楼层")
    elements = [(f.id, e) for f in floors for e in (*f.items, *f.doorways, *f.windows)]
    devices = {e.device_id: floor_id for floor_id, e in elements if e.device_id}
    actions: list[dict] = []
    sessions: list[str] = []
    if devices:
        # 按运行快照检查。已开始后被编辑过的场景仍可能在等待执行下一步。
        params = (json.dumps(sorted(devices)),)
        if db.execute("""
            SELECT 1 FROM own_device_commands WHERE status IN ('pending', 'running')
              AND device_id IN (SELECT value FROM json_each(?)) LIMIT 1
        """, params).fetchone():
            raise LayoutError("ARCHIVE_BUSY", "楼层中还有设备命令正在执行，请等待命令结束后重试", 409)
        if db.execute("""
            SELECT 1 FROM own_scene_runs AS r, json_each(r.config_snapshot_json, '$.actions') AS a
            WHERE r.status IN ('pending', 'running')
              AND json_extract(a.value, '$.deviceId') IN (SELECT value FROM json_each(?)) LIMIT 1
        """, params).fetchone():
            raise LayoutError("ARCHIVE_BUSY", "楼层设备仍在参与场景执行，请等待场景结束后重试", 409)
        sessions = [row[0] for row in db.execute("""
            SELECT id FROM own_temperature_sessions WHERE ended_at IS NULL
              AND device_id IN (SELECT value FROM json_each(?)) ORDER BY id
        """, params)]
        actions = [dict(row) for row in db.execute("""
            SELECT a.scene_id, s.name, s.updated_at, s.enabled, s.use_default_actions,
                   a.position, a.device_id, a.action_type, a.capability_key, a.delay_ms, a.parameters_json
            FROM own_scene_actions a JOIN own_scenes s ON s.id = a.scene_id
            WHERE a.device_id IN (SELECT value FROM json_each(?)) ORDER BY a.scene_id, a.position
        """, params)]

    # 这只是确认范围的一致性摘要。权限与数据隔离由身份和连接所属账号保证。
    content = json.dumps([home.revision, sorted(ids), devices, actions, sessions], sort_keys=True)
    scenes = {action["scene_id"]: action["name"] for action in actions}
    return ArchivePlan(ArchiveImpact(
        token=sha256(content.encode()).hexdigest(), floor_names=[f.name for f in floors],
        room_count=sum(len(f.rooms) for f in floors), element_count=len(elements),
        device_count=len(devices), session_count=len(sessions), scene_names=list(scenes.values()),
        action_count=len(actions),
    ), actions, devices)


def archive_floors(db: Connection, home: HomeLayout, ids: set[str], token: str | None, now: str) -> None:
    plan = inspect_archive(db, home, ids)
    if token != plan.impact.token:
        raise LayoutError("ARCHIVE_CHANGED", "请重新核对要归档的楼层、场景和设备后确认", 409)

    snapshot = json.loads(db.execute("SELECT layout_json FROM own_homes").fetchone()[0])
    for geometry in snapshot.pop("floors"):
        floor_id = geometry["id"]
        if floor_id not in ids:
            continue
        archive = {
            "layout": {**snapshot, "floors": [geometry]},
            "sceneActions": [a for a in plan.actions if plan.device_floors[a["device_id"]] == floor_id],
        }
        db.execute("""
            UPDATE floors SET archived_at = ?, updated_at = ?, archive_json = ?
            WHERE owner_id = current_owner() AND id = ? AND archived_at IS NULL
        """, (now, now, json.dumps(archive, ensure_ascii=False), floor_id))

    for scene_id in sorted({a["scene_id"] for a in plan.actions}):
        db.execute("""
            UPDATE scenes SET enabled = 0, use_default_actions = 0, updated_at = ?
            WHERE owner_id = current_owner() AND id = ?
        """, (now, scene_id))
        db.execute("""
            DELETE FROM scene_actions WHERE owner_id = current_owner() AND scene_id = ?
              AND device_id IN (SELECT value FROM json_each(?))
        """, (scene_id, json.dumps(list(plan.device_floors))))
        # 只向前压缩序号，保留其他楼层动作的先后、延迟和参数。
        remaining = db.execute("""
            SELECT position FROM own_scene_actions WHERE scene_id = ? ORDER BY position
        """, (scene_id,)).fetchall()
        for index, row in enumerate(remaining):
            if index != row["position"]:
                db.execute("""
                    UPDATE scene_actions SET position = ?
                    WHERE owner_id = current_owner() AND scene_id = ? AND position = ?
                """, (index, scene_id, row["position"]))
