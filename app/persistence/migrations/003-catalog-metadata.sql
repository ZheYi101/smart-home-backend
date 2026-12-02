-- SQLite 迁移 003，扩充家具模板、设备类型和能力元数据。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

INSERT OR IGNORE INTO device_types (id, name) VALUES
    ('builtin.air_conditioner', '空调'),
    ('builtin.curtain', '窗帘');

INSERT OR IGNORE INTO device_capabilities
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
    ('builtin.curtain', 'opening', 'number', 1, '%', '{"min":0,"max":100}', '0');

UPDATE devices
SET state_json = json_set(state_json, '$.brightness', 80, '$.colorTemperature', 4000),
    version = version + 1,
    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE device_type_id = 'builtin.light'
  AND (json_extract(state_json, '$.brightness') IS NULL
       OR json_extract(state_json, '$.colorTemperature') IS NULL);

UPDATE furniture_types
SET config_schema_json = '{"properties":[{"key":"material","label":"材质","type":"enum","default":"布艺","options":["布艺","皮质","木质"]},{"key":"color","label":"颜色","type":"color","default":"#d8e6cd"}]}'
WHERE id = 'builtin.sofa' AND config_schema_json = '{}';

UPDATE furniture_types
SET config_schema_json = '{"properties":[{"key":"mount","label":"安装方式","type":"enum","default":"台灯","options":["台灯","落地灯","吊灯"]}]}'
WHERE id = 'builtin.lamp' AND config_schema_json = '{}';

INSERT OR IGNORE INTO furniture_types
    (id, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref, config_schema_json, device_type_id)
VALUES
    ('builtin.dining-table', '餐桌', 'furniture', 140, 80, 75, 'table',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2220%22 width=%2264%22 height=%2210%22 rx=%223%22 fill=%22%23a16207%22/%3E%3Cpath d=%22M16 30v24m48-24v24%22 stroke=%22%23713f12%22 stroke-width=%225%22/%3E%3C/svg%3E',
     '{"properties":[{"key":"material","label":"材质","type":"enum","default":"木质","options":["木质","玻璃","石材"]},{"key":"seats","label":"座位数","type":"number","default":4,"minimum":2,"maximum":12}]}',
     NULL),
    ('builtin.bed', '床', 'furniture', 160, 200, 50, 'bed',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2218%22 width=%2264%22 height=%2234%22 rx=%225%22 fill=%22%238b5cf6%22/%3E%3Crect x=%2212%22 y=%2212%22 width=%2218%22 height=%2214%22 rx=%224%22 fill=%22%23c4b5fd%22/%3E%3Crect x=%2234%22 y=%2212%22 width=%2218%22 height=%2214%22 rx=%224%22 fill=%22%23c4b5fd%22/%3E%3C/svg%3E',
     '{"properties":[{"key":"size","label":"床型","type":"enum","default":"1.8m","options":["1.5m","1.8m"]},{"key":"softness","label":"软硬度","type":"enum","default":"适中","options":["偏软","适中","偏硬"]}]}',
     NULL),
    ('builtin.air-conditioner', '空调', 'appliance', 90, 28, 28, 'ac',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%228%22 y=%2216%22 width=%2264%22 height=%2220%22 rx=%226%22 fill=%22%23e5e7eb%22 stroke=%22%2394a3b8%22 stroke-width=%223%22/%3E%3Cpath d=%22M16 40c8 6 40 6 48 0%22 stroke=%22%2360a5fa%22 stroke-width=%223%22 fill=%22none%22/%3E%3C/svg%3E',
     '{"properties":[{"key":"mount","label":"安装方式","type":"enum","default":"壁挂","options":["壁挂","柜机","中央空调"]}]}',
     'builtin.air_conditioner'),
    ('builtin.curtain', '窗帘', 'curtain', 200, 12, 220, 'curtain',
     'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Cpath d=%22M12 10h18v40H12z%22 fill=%22%23f6d99a%22/%3E%3Cpath d=%22M50 10h18v40H50z%22 fill=%22%23f6d99a%22/%3E%3Cpath d=%22M21 10v40M59 10v40%22 stroke=%22%23d4a94f%22 stroke-width=%223%22/%3E%3C/svg%3E',
     '{"properties":[{"key":"fabric","label":"面料","type":"enum","default":"棉麻","options":["棉麻","遮光","纱帘"]}]}',
     'builtin.curtain');

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 3;
COMMIT;
PRAGMA foreign_keys = ON;
