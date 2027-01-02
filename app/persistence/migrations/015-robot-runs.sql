-- E2 清扫记录：每次任务收尾落一条历史（完成 / 部分完成 / 手动停止 / 中断），只增不改。
-- 沿用 013 的账号归属与 own_ 视图模式；设备只归档不删除，历史一直保留。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TEMP TABLE migration_version_guard (version INTEGER CHECK (version = 14));
INSERT INTO migration_version_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_version_guard;

CREATE TABLE IF NOT EXISTS robot_runs (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    floor_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('completed', 'partial', 'stopped', 'interrupted')),
    scope_json TEXT NOT NULL DEFAULT 'null' CHECK (scope_json = 'null' OR json_type(scope_json) = 'object'),
    covered_cells INTEGER NOT NULL DEFAULT 0 CHECK (covered_cells >= 0),
    total_cells INTEGER NOT NULL DEFAULT 0 CHECK (total_cells >= 0),
    unreachable_cells INTEGER NOT NULL DEFAULT 0 CHECK (unreachable_cells >= 0),
    cell_cm INTEGER NOT NULL DEFAULT 25 CHECK (cell_cm > 0),
    duration_seconds REAL NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
    message TEXT,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id)
) STRICT;

CREATE INDEX IF NOT EXISTS robot_runs_device_idx ON robot_runs(owner_id, device_id, finished_at DESC);

CREATE VIEW IF NOT EXISTS own_robot_runs AS SELECT * FROM robot_runs WHERE owner_id = current_owner();

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 15;
COMMIT;
PRAGMA foreign_keys = ON;
