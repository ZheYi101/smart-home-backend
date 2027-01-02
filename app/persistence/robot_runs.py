"""E2 清扫记录的 SQLite 仓储：任务收尾写入一条，列表按结束时间倒序。"""
import json

from app.domain.robot import RobotRun, RobotRunList, RobotScope
from app.persistence.sqlite import SQLiteDatabase

RUN_QUERY = """
    SELECT id, device_id, floor_id, started_at, finished_at, status, scope_json,
           covered_cells, total_cells, unreachable_cells, cell_cm, duration_seconds, message
    FROM own_robot_runs
"""


def _run(row) -> RobotRun:
    scope = json.loads(row["scope_json"]) if row["scope_json"] else None
    return RobotRun(
        id=row["id"],
        device_id=row["device_id"],
        floor_id=row["floor_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=row["status"],
        scope=RobotScope.model_validate(scope) if isinstance(scope, dict) else None,
        covered_cells=row["covered_cells"],
        total_cells=row["total_cells"],
        unreachable_cells=row["unreachable_cells"],
        cell_cm=row["cell_cm"],
        duration_seconds=row["duration_seconds"],
        message=row["message"] or "",
    )


class SQLiteRobotRunRepository:
    def __init__(self, database: SQLiteDatabase) -> None:
        self._database = database

    def add(self, run: RobotRun) -> RobotRun:
        scope = run.scope.model_dump(by_alias=True) if run.scope else None
        with self._database.session() as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                INSERT INTO robot_runs
                    (id, device_id, floor_id, started_at, finished_at, status, scope_json,
                     covered_cells, total_cells, unreachable_cells, cell_cm, duration_seconds, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                run.id, run.device_id, run.floor_id, run.started_at, run.finished_at, run.status,
                json.dumps(scope, ensure_ascii=False) if scope is not None else "null",
                run.covered_cells, run.total_cells, run.unreachable_cells,
                run.cell_cm, run.duration_seconds, run.message,
            ))
        return run

    def list(self, device_id: str, limit: int = 20) -> RobotRunList:
        with self._database.session() as connection:
            rows = connection.execute(
                RUN_QUERY + " WHERE device_id = ? ORDER BY finished_at DESC, id DESC LIMIT ?",
                (device_id, limit),
            ).fetchall()
        return RobotRunList(items=[_run(row) for row in rows])
