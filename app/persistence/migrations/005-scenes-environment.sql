-- SQLite 迁移 005，增加环境季节字段并初始化回家、离家、睡眠预设场景。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

ALTER TABLE environment_samples ADD COLUMN season TEXT
    CHECK (season IS NULL OR season IN ('summer', 'winter', 'transition'));

-- 账号模块接入前，场景运行使用演示用户作为操作者。
INSERT OR IGNORE INTO users (id, username, display_name, role, password_hash, disabled)
VALUES ('system-demo', 'system-demo', '演示用户', 'admin', '!', 0);

INSERT OR IGNORE INTO scenes (id, kind, name, enabled, conditions_json, updated_at) VALUES
    ('scene-home', 'home', '回家', 1,
     '{"requireConfirmedEmpty":false,"requireAnyDeviceOnline":true}',
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('scene-away', 'away', '离家', 1,
     '{"requireConfirmedEmpty":true,"requireAnyDeviceOnline":true}',
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ('scene-sleep', 'sleep', '睡眠', 1,
     '{"requireConfirmedEmpty":false,"requireAnyDeviceOnline":true}',
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));

-- 回家：开灯、调到 70% 亮度，再按环境数据启动空调温控。
INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-home', 0, 'device_command', d.id, 'power', 0, '{"value":true}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.light' AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-home', 1, 'device_command', d.id, 'brightness', 0, '{"value":70}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.light' AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-home', 2, 'dynamic_temperature', d.id, NULL, 0, '{}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.air_conditioner'
  AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

-- 离家：关灯、结束温控并关闭空调，延时关闭窗帘。
INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-away', 0, 'device_command', d.id, 'power', 0, '{"value":false}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.light' AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-away', 1, 'stop_temperature', d.id, NULL, 0,
       '{"powerOff":true,"reason":"离家场景结束自动温控"}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.air_conditioner'
  AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-away', 2, 'device_command', d.id, 'opening', 1000, '{"value":0}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.curtain'
  AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

-- 睡眠：主灯调至低亮暖光，延时熄灯。
INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-sleep', 0, 'device_command', d.id, 'brightness', 0, '{"value":20}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.light' AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-sleep', 1, 'device_command', d.id, 'colorTemperature', 0, '{"value":2700}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.light' AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

INSERT OR IGNORE INTO scene_actions
    (scene_id, position, action_type, device_id, capability_key, delay_ms, parameters_json)
SELECT 'scene-sleep', 2, 'device_command', d.id, 'power', 5000, '{"value":false}'
FROM devices AS d
JOIN items AS i ON i.id = d.item_id
WHERE d.device_type_id = 'builtin.light' AND d.archived_at IS NULL AND i.archived_at IS NULL
ORDER BY d.id LIMIT 1;

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 5;
COMMIT;
PRAGMA foreign_keys = ON;
