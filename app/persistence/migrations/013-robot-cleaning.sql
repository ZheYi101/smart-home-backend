-- E2 可移动设备：机器人运行时状态、覆盖路径与轨迹。沿用设备与楼层几何，不新增布局来源。
BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS robots (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    device_id TEXT NOT NULL,
    floor_id TEXT NOT NULL,
    x_cm REAL NOT NULL,
    y_cm REAL NOT NULL,
    dock_x_cm REAL NOT NULL,
    dock_y_cm REAL NOT NULL,
    heading_deg REAL NOT NULL DEFAULT 0,
    battery_percent REAL NOT NULL DEFAULT 100 CHECK (battery_percent >= 0 AND battery_percent <= 100),
    status TEXT NOT NULL DEFAULT 'idle'
        CHECK (status IN ('idle', 'cleaning', 'paused', 'returning', 'charging', 'unreachable')),
    coverage_percent REAL NOT NULL DEFAULT 0,
    plan_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(plan_json) AND json_type(plan_json) = 'object'),
    trail_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(trail_json) AND json_type(trail_json) = 'array'),
    message TEXT,
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, device_id),
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id)
) STRICT;

CREATE VIEW IF NOT EXISTS own_robots AS SELECT * FROM robots WHERE owner_id = current_owner();

-- 已建账号也补齐机器人模板与能力，新账号由 account_defaults.sql 初始化。
INSERT OR IGNORE INTO device_types (owner_id, id, name)
SELECT id, 'builtin.robot_vacuum', '扫地机器人' FROM users;

INSERT OR IGNORE INTO device_capabilities
    (owner_id, device_type_id, capability_key, value_type, writable, unit, constraints_json, default_json)
SELECT u.id, 'builtin.robot_vacuum', 'power', 'boolean', 1, NULL, '{}', 'false' FROM users u
UNION ALL
SELECT u.id, 'builtin.robot_vacuum', 'status', 'enum', 0, NULL,
       '{"options":["idle","cleaning","paused","returning","charging","unreachable"]}', '"idle"' FROM users u
UNION ALL
SELECT u.id, 'builtin.robot_vacuum', 'batteryPercent', 'number', 0, '%', '{"min":0,"max":100}', '100' FROM users u;

INSERT OR IGNORE INTO item_types
    (owner_id, id, element_kind, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
     default_anchor_type, config_schema_json, render_key, device_type_id)
SELECT u.id, 'builtin.robot-vacuum', 'item', '扫地机器人', 'appliance', 34, 34, 9, 'robot-vacuum',
       'data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2080%2060%22%3E%3Ccircle%20cx%3D%2240%22%20cy%3D%2230%22%20r%3D%2224%22%20fill%3D%22%235b7287%22%20stroke%3D%22%23334155%22%20stroke-width%3D%224%22%2F%3E%3Ccircle%20cx%3D%2240%22%20cy%3D%2230%22%20r%3D%2214%22%20fill%3D%22%23cbd5e1%22%2F%3E%3Cpath%20d%3D%22M40%2016v10%22%20stroke%3D%22%23a74424%22%20stroke-width%3D%224%22%20stroke-linecap%3D%22round%22%2F%3E%3C%2Fsvg%3E',
       'floor', '{}', 'builtin.robot-vacuum', 'builtin.robot_vacuum' FROM users u;

PRAGMA user_version = 13;
COMMIT;
