"""E2 机器人运行时状态的 SQLite 仓储。"""
import json
import sqlite3

from app.domain.devices import utc_now
from app.domain.robot import DEFAULT_CELL_CM, GridPoint, RobotScope, RobotState, TrailPoint
from app.persistence.sqlite import SQLiteDatabase

ROBOT_QUERY = """
    SELECT r.device_id, r.floor_id, r.x_cm, r.y_cm, r.dock_x_cm, r.dock_y_cm, r.heading_deg, r.battery_percent,
           r.status, r.coverage_percent, r.plan_json, r.trail_json, r.message,
           r.version, r.updated_at, d.item_id, i.name
    FROM own_robots AS r
    JOIN own_devices AS d ON d.id = r.device_id
    JOIN own_items AS i ON i.id = d.item_id
    WHERE d.archived_at IS NULL AND i.archived_at IS NULL
"""


def _state(row: sqlite3.Row) -> RobotState:
    plan = json.loads(row["plan_json"])
    trail = json.loads(row["trail_json"])
    path = [GridPoint(x_cm=point["x_cm"], y_cm=point["y_cm"]) for point in plan.get("path", [])]
    # 旧快照没有首次到达标记时，按旧行为把每个路径点都计为覆盖。
    marks = plan.get("marks")
    if marks is None:
        marks = [True] * len(path)
    return RobotState(
        device_id=row["device_id"],
        item_id=row["item_id"],
        floor_id=row["floor_id"],
        name=row["name"],
        x_cm=row["x_cm"],
        y_cm=row["y_cm"],
        dock_x_cm=row["dock_x_cm"],
        dock_y_cm=row["dock_y_cm"],
        heading_deg=row["heading_deg"],
        battery_percent=row["battery_percent"],
        status=row["status"],
        coverage_percent=row["coverage_percent"],
        covered_cells=int(plan.get("coveredCells", 0)),
        total_cells=int(plan.get("totalCells", 0)),
        unreachable_cells=int(plan.get("unreachableCells", 0)),
        scope=RobotScope.model_validate(plan["scope"]) if plan.get("scope") else None,
        path=path,
        marks=marks,
        resume_path=[GridPoint(x_cm=point["x_cm"], y_cm=point["y_cm"]) for point in plan.get("resumePath", [])],
        resume_marks=list(plan.get("resumeMarks", [])),
        paused_from=plan.get("pausedFrom") or "",
        closed_doors=list(plan.get("closedDoors", [])),
        cell_cm=int(plan.get("cellCm", DEFAULT_CELL_CM)),
        started_at=plan.get("startedAt"),
        pending_status=plan.get("pendingStatus") or "",
        pending_result=plan.get("pendingResult") or "",
        suction=plan.get("suction") or "standard",
        trail=[TrailPoint(
            x_cm=point["x_cm"], y_cm=point["y_cm"],
            heading_deg=point["heading_deg"], at=point["at"],
        ) for point in trail],
        message=row["message"] or "",
        version=row["version"],
        updated_at=row["updated_at"],
    )


class SQLiteRobotRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def list(self) -> list[RobotState]:
        with self._database.session() as connection:
            connection.execute("BEGIN")
            return [_state(row) for row in connection.execute(
                ROBOT_QUERY + " ORDER BY i.name, r.device_id"
            )]

    def get(self, device_id: str) -> RobotState | None:
        with self._database.session() as connection:
            row = connection.execute(ROBOT_QUERY + " AND r.device_id = ?", (device_id,)).fetchone()
            return None if row is None else _state(row)

    def save(self, state: RobotState) -> RobotState:
        version = state.version + 1
        updated_at = utc_now()
        plan = {
            "coveredCells": state.covered_cells,
            "totalCells": state.total_cells,
            "unreachableCells": state.unreachable_cells,
            "scope": state.scope.model_dump(by_alias=True) if state.scope else None,
            "path": [point.model_dump() for point in state.path],
            "marks": list(state.marks),
            "resumePath": [point.model_dump() for point in state.resume_path],
            "resumeMarks": list(state.resume_marks),
            "pausedFrom": state.paused_from,
            "closedDoors": list(state.closed_doors),
            "cellCm": state.cell_cm,
            "startedAt": state.started_at,
            "pendingStatus": state.pending_status,
            "pendingResult": state.pending_result,
            "suction": state.suction,
        }
        trail = [point.model_dump() for point in state.trail]
        with self._database.session() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                INSERT INTO robots
                    (device_id, floor_id, x_cm, y_cm, dock_x_cm, dock_y_cm, heading_deg,
                     battery_percent, status, coverage_percent, plan_json, trail_json,
                     message, version, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, device_id) DO UPDATE SET
                    floor_id = excluded.floor_id,
                    x_cm = excluded.x_cm,
                    y_cm = excluded.y_cm,
                    dock_x_cm = excluded.dock_x_cm,
                    dock_y_cm = excluded.dock_y_cm,
                    heading_deg = excluded.heading_deg,
                    battery_percent = excluded.battery_percent,
                    status = excluded.status,
                    coverage_percent = excluded.coverage_percent,
                    plan_json = excluded.plan_json,
                    trail_json = excluded.trail_json,
                    message = excluded.message,
                    version = excluded.version,
                    updated_at = excluded.updated_at
            """, (
                state.device_id, state.floor_id, state.x_cm, state.y_cm,
                state.dock_x_cm if state.dock_x_cm is not None else state.x_cm,
                state.dock_y_cm if state.dock_y_cm is not None else state.y_cm,
                state.heading_deg, state.battery_percent, state.status, state.coverage_percent,
                json.dumps(plan, ensure_ascii=False), json.dumps(trail, ensure_ascii=False),
                state.message, version, updated_at,
            ))
        return state.model_copy(update={"version": version, "updated_at": updated_at})
