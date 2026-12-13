-- SQLite 迁移 007，开发期破坏性重建布局 schema；会清空所有现有业务数据。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TEMP TABLE migration_version_guard (version INTEGER CHECK (version = 6));
INSERT INTO migration_version_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_version_guard;

-- Remove dependent records first. The relational tables remain available for new runtime data.
DELETE FROM scene_run_steps;
DELETE FROM temperature_sessions;
DELETE FROM scene_runs;
DELETE FROM scene_actions;
DELETE FROM device_state_history;
DELETE FROM device_commands;
DELETE FROM devices;
DELETE FROM environment_samples;
DELETE FROM sessions;
DELETE FROM scenes;
DELETE FROM users;

DROP TABLE walls;
DROP TABLE items;
DROP TABLE rooms;
DROP TABLE floors;
DROP TABLE homes;
DROP TABLE furniture_types;
DROP TABLE device_capabilities;
DROP TABLE device_types;

CREATE TABLE homes (
    id TEXT PRIMARY KEY,
    singleton INTEGER NOT NULL DEFAULT 1 UNIQUE CHECK (singleton = 1),
    name TEXT NOT NULL,
    layout_json TEXT NOT NULL CHECK (json_valid(layout_json) AND json_type(layout_json) = 'object'),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
) STRICT;

CREATE TABLE floors (
    id TEXT PRIMARY KEY,
    home_id TEXT NOT NULL REFERENCES homes(id),
    name TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE rooms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    room_type TEXT NOT NULL DEFAULT 'other',
    archived_at TEXT
) STRICT;

CREATE TABLE device_types (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
) STRICT;

CREATE TABLE device_capabilities (
    device_type_id TEXT NOT NULL REFERENCES device_types(id),
    capability_key TEXT NOT NULL,
    value_type TEXT NOT NULL CHECK (value_type IN ('boolean', 'number', 'enum')),
    writable INTEGER NOT NULL CHECK (writable IN (0, 1)),
    unit TEXT,
    constraints_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(constraints_json) AND json_type(constraints_json) = 'object'),
    default_json TEXT NOT NULL CHECK (json_valid(default_json)),
    PRIMARY KEY (device_type_id, capability_key)
) STRICT;

CREATE TABLE item_types (
    id TEXT PRIMARY KEY,
    element_kind TEXT NOT NULL CHECK (element_kind IN ('item', 'doorway', 'window')),
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    width_cm REAL NOT NULL CHECK (width_cm > 0),
    depth_cm REAL NOT NULL CHECK (depth_cm > 0),
    height_cm REAL NOT NULL CHECK (height_cm > 0),
    icon_ref TEXT NOT NULL,
    image_ref TEXT NOT NULL CHECK (length(trim(image_ref)) > 0),
    default_anchor_type TEXT NOT NULL DEFAULT 'floor'
        CHECK (default_anchor_type IN ('floor', 'wall', 'ceiling')),
    config_schema_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(config_schema_json) AND json_type(config_schema_json) = 'object'),
    render_key TEXT NOT NULL CHECK (length(trim(render_key)) > 0),
    device_type_id TEXT REFERENCES device_types(id),
    UNIQUE (id, element_kind),
    UNIQUE (element_kind, name)
) STRICT;

CREATE TABLE items (
    id TEXT PRIMARY KEY,
    element_kind TEXT NOT NULL CHECK (element_kind IN ('item', 'doorway', 'window')),
    item_type_id TEXT NOT NULL,
    name TEXT NOT NULL,
    properties_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(properties_json) AND json_type(properties_json) = 'object'),
    anchor_type TEXT NOT NULL CHECK (anchor_type IN ('floor', 'wall', 'ceiling')),
    archived_at TEXT,
    FOREIGN KEY (item_type_id, element_kind) REFERENCES item_types(id, element_kind)
) STRICT;

CREATE INDEX item_types_catalog_idx ON item_types(element_kind, category, name);
CREATE INDEX items_type_idx ON items(item_type_id, element_kind);

INSERT INTO device_types (id, name) VALUES
    ('builtin.light', '基础灯具'),
    ('builtin.air_conditioner', '空调'),
    ('builtin.curtain', '窗帘'),
    ('builtin.smart-door', '智能门'),
    ('builtin.motorized-window', '电动窗');

INSERT INTO device_capabilities
    (device_type_id, capability_key, value_type, writable, unit, constraints_json, default_json)
VALUES
    ('builtin.light', 'power', 'boolean', 1, NULL, '{}', 'false'),
    ('builtin.light', 'brightness', 'number', 1, '%', '{"min":0,"max":100}', '80'),
    ('builtin.light', 'colorTemperature', 'number', 1, 'K', '{"min":2700,"max":6500}', '4000'),
    ('builtin.air_conditioner', 'power', 'boolean', 1, NULL, '{}', 'false'),
    ('builtin.air_conditioner', 'targetTemperature', 'number', 1, '°C', '{"min":16,"max":30}', '26'),
    ('builtin.air_conditioner', 'mode', 'enum', 1, NULL,
        '{"options":["cool","heat","fan","dry","auto"]}', '"cool"'),
    ('builtin.air_conditioner', 'fanSpeed', 'enum', 1, NULL,
        '{"options":["low","medium","high","auto"]}', '"auto"'),
    ('builtin.curtain', 'opening', 'number', 1, '%', '{"min":0,"max":100}', '0'),
    ('builtin.smart-door', 'open', 'boolean', 1, NULL, '{}', 'false'),
    ('builtin.smart-door', 'locked', 'boolean', 1, NULL, '{}', 'true'),
    ('builtin.motorized-window', 'opening', 'number', 1, '%', '{"min":0,"max":100}', '0'),
    ('builtin.motorized-window', 'locked', 'boolean', 1, NULL, '{}', 'false');

INSERT INTO item_types
    (id, element_kind, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref,
     default_anchor_type, config_schema_json, render_key, device_type_id)
VALUES
    ('builtin.sofa', 'item', '基础沙发', 'furniture', 160, 80, 75, 'sofa',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%2210%22 y=%2218%22 width=%2260%22 height=%2228%22 rx=%226%22 fill=%22%235b7287%22/%3E%3Cpath d=%22M18 34h44M18 46v6m44-6v6%22 stroke=%22%23334155%22 stroke-width=%224%22/%3E%3C/svg%3E',
     'floor',
     '{"properties":[{"key":"material","label":"材质","type":"enum","default":"布艺","options":["布艺","皮质","木质"]},{"key":"color","label":"颜色","type":"color","default":"#d8e6cd"}]}',
     'builtin.sofa', NULL),
    ('builtin.lamp', 'item', '基础智能灯', 'lighting', 30, 30, 140, 'lamp',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Cpath d=%22M32 8h16l10 25H22z%22 fill=%22%23f6d99a%22/%3E%3Cpath d=%22M40 33v20m-12 0h24%22 stroke=%22%23334155%22 stroke-width=%224%22/%3E%3C/svg%3E',
     'floor',
     '{"properties":[{"key":"mount","label":"安装方式","type":"enum","default":"台灯","options":["台灯","落地灯","吊灯"]}]}',
     'builtin.lamp', 'builtin.light'),
    ('builtin.dining-table', 'item', '餐桌', 'furniture', 140, 80, 75, 'table',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2220%22 width=%2264%22 height=%2210%22 rx=%223%22 fill=%22%23a16207%22/%3E%3Cpath d=%22M16 30v24m48-24v24%22 stroke=%22%23713f12%22 stroke-width=%225%22/%3E%3C/svg%3E',
     'floor',
     '{"properties":[{"key":"material","label":"材质","type":"enum","default":"木质","options":["木质","玻璃","石材"]},{"key":"seats","label":"座位数","type":"number","default":4,"minimum":2,"maximum":12}]}',
     'builtin.dining-table', NULL),
    ('builtin.bed', 'item', '床', 'furniture', 160, 200, 50, 'bed',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2218%22 width=%2264%22 height=%2234%22 rx=%225%22 fill=%22%238b5cf6%22/%3E%3Crect x=%2212%22 y=%2212%22 width=%2218%22 height=%2214%22 rx=%224%22 fill=%22%23c4b5fd%22/%3E%3Crect x=%2234%22 y=%2212%22 width=%2218%22 height=%2214%22 rx=%224%22 fill=%22%23c4b5fd%22/%3E%3C/svg%3E',
     'floor',
     '{"properties":[{"key":"size","label":"床型","type":"enum","default":"1.8m","options":["1.5m","1.8m"]},{"key":"softness","label":"软硬度","type":"enum","default":"适中","options":["偏软","适中","偏硬"]}]}',
     'builtin.bed', NULL),
    ('builtin.air-conditioner', 'item', '空调', 'appliance', 90, 28, 28, 'ac',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2216%22 width=%2264%22 height=%2220%22 rx=%226%22 fill=%22%23e5e7eb%22 stroke=%22%2394a3b8%22 stroke-width=%223%22/%3E%3Cpath d=%22M16 40c8 6 40 6 48 0%22 stroke=%22%2360a5fa%22 stroke-width=%223%22 fill=%22none%22/%3E%3C/svg%3E',
     'wall',
     '{"properties":[{"key":"mount","label":"安装方式","type":"enum","default":"壁挂","options":["壁挂","柜机","中央空调"]}]}',
     'builtin.air-conditioner', 'builtin.air_conditioner'),
    ('builtin.curtain', 'item', '窗帘', 'curtain', 200, 12, 220, 'curtain',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Cpath d=%22M12 10h18v40H12z%22 fill=%22%23f6d99a%22/%3E%3Cpath d=%22M50 10h18v40H50z%22 fill=%22%23f6d99a%22/%3E%3Cpath d=%22M21 10v40M59 10v40%22 stroke=%22%23d4a94f%22 stroke-width=%223%22/%3E%3C/svg%3E',
     'wall',
     '{"properties":[{"key":"fabric","label":"面料","type":"enum","default":"棉麻","options":["棉麻","遮光","纱帘"]}]}',
     'builtin.curtain', 'builtin.curtain'),
    ('builtin.doorway', 'doorway', '门洞', 'opening', 90, 14, 210, 'door',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%2220%22 y=%228%22 width=%2240%22 height=%2246%22 fill=%22%23a8a29e%22/%3E%3Crect x=%2226%22 y=%2214%22 width=%2228%22 height=%2240%22 fill=%22%23ded7cc%22/%3E%3C/svg%3E',
     'wall', '{}', 'builtin.doorway', NULL),
    ('builtin.smart-door', 'doorway', '智能门', 'opening', 90, 14, 210, 'smart-door',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%2220%22 y=%228%22 width=%2240%22 height=%2246%22 fill=%22%23713f12%22/%3E%3Crect x=%2226%22 y=%2214%22 width=%2228%22 height=%2240%22 fill=%22%23a16207%22/%3E%3Ccircle cx=%2248%22 cy=%2234%22 r=%223%22 fill=%22%23f6d99a%22/%3E%3C/svg%3E',
     'wall', '{}', 'builtin.smart-door', 'builtin.smart-door'),
    ('builtin.window', 'window', '窗户', 'opening', 180, 14, 120, 'window',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2214%22 width=%2264%22 height=%2232%22 fill=%22%23bfdbfe%22 stroke=%22%2364748b%22 stroke-width=%223%22/%3E%3Cpath d=%22M40 14v32M8 30h64%22 stroke=%22%2364748b%22 stroke-width=%222%22/%3E%3C/svg%3E',
     'wall', '{}', 'builtin.window', NULL),
    ('builtin.motorized-window', 'window', '电动窗', 'opening', 180, 14, 120, 'motorized-window',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2214%22 width=%2264%22 height=%2232%22 fill=%22%23dbeafe%22 stroke=%22%232563eb%22 stroke-width=%223%22/%3E%3Cpath d=%22M40 14v32M8 30h64%22 stroke=%22%232563eb%22 stroke-width=%222%22/%3E%3Ccircle cx=%2264%22 cy=%2224%22 r=%224%22 fill=%22%232563eb%22/%3E%3C/svg%3E',
     'wall', '{}', 'builtin.motorized-window', 'builtin.motorized-window');

INSERT INTO users (id, username, display_name, role, password_hash, disabled)
VALUES ('system-demo', 'system-demo', '演示用户', 'admin', '!', 0);

INSERT INTO scenes (id, kind, name, enabled, conditions_json, updated_at, use_default_actions) VALUES
    ('scene-home', 'home', '回家', 1,
     '{"requireConfirmedEmpty":false,"requireAnyDeviceOnline":true}',
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 1),
    ('scene-away', 'away', '离家', 1,
     '{"requireConfirmedEmpty":true,"requireAnyDeviceOnline":true}',
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 1),
    ('scene-sleep', 'sleep', '睡眠', 1,
     '{"requireConfirmedEmpty":false,"requireAnyDeviceOnline":true}',
     strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 1);

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 7;
COMMIT;
PRAGMA foreign_keys = ON;
