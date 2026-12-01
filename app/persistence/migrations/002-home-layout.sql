-- SQLite 迁移 002，扩展为多层户型，保留实体标识和外键。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TABLE homes (
    id TEXT PRIMARY KEY,
    singleton INTEGER NOT NULL DEFAULT 1 UNIQUE CHECK (singleton = 1),
    name TEXT NOT NULL,
    boundary_json TEXT NOT NULL CHECK (json_valid(boundary_json) AND json_type(boundary_json) = 'array'),
    default_floor_height_cm REAL NOT NULL CHECK (default_floor_height_cm > 0),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0)
) STRICT;

-- A legacy floor had no outside outline. Enclose its rooms and walls in a rectangle.
WITH points(x, y) AS (
    SELECT json_extract(vertex.value, '$.xCm'), json_extract(vertex.value, '$.yCm')
    FROM rooms, json_each(rooms.boundary_json) AS vertex
    WHERE rooms.archived_at IS NULL AND vertex.type = 'object'
    UNION ALL SELECT x1_cm, y1_cm FROM walls
    UNION ALL SELECT x2_cm, y2_cm FROM walls
), bounds AS (
    SELECT min(coalesce(min(x), 0), 0) AS x1, min(coalesce(min(y), 0), 0) AS y1,
           max(coalesce(max(x), 800), 800) AS x2, max(coalesce(max(y), 600), 600) AS y2
    FROM points
)
INSERT INTO homes (id, name, boundary_json, default_floor_height_cm)
SELECT 'home', '我的家', json_array(
    json_object('xCm', x1, 'yCm', y1), json_object('xCm', x2, 'yCm', y1),
    json_object('xCm', x2, 'yCm', y2), json_object('xCm', x1, 'yCm', y2)
), max(280, coalesce((SELECT max(height_cm) FROM walls), 0),
            coalesce((SELECT max(height_cm) FROM items WHERE archived_at IS NULL), 0))
FROM bounds WHERE EXISTS (SELECT 1 FROM floors);

CREATE TABLE floors_new (
    id TEXT PRIMARY KEY,
    home_id TEXT NOT NULL REFERENCES homes(id),
    level INTEGER NOT NULL CHECK (level >= 0),
    name TEXT NOT NULL,
    boundary_json TEXT CHECK (boundary_json IS NULL OR (json_valid(boundary_json) AND json_type(boundary_json) = 'array')),
    height_override_cm REAL CHECK (height_override_cm IS NULL OR height_override_cm > 0),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at TEXT NOT NULL,
    UNIQUE (home_id, level)
) STRICT;

INSERT INTO floors_new (id, home_id, level, name, revision, updated_at)
SELECT id, 'home', 0, name, revision, updated_at FROM floors;
DROP TABLE floors;
ALTER TABLE floors_new RENAME TO floors;

ALTER TABLE items ADD COLUMN z_cm REAL NOT NULL DEFAULT 0 CHECK (z_cm >= 0);
UPDATE items SET z_cm = height_cm / 2;

INSERT INTO device_types (id, name) VALUES ('builtin.light', '基础灯具') ON CONFLICT DO NOTHING;
INSERT INTO device_capabilities (device_type_id, capability_key, value_type, writable, default_json)
SELECT id, 'power', 'boolean', 1, 'false' FROM device_types WHERE id = 'builtin.light'
ON CONFLICT DO NOTHING;

INSERT INTO furniture_types (id, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref)
VALUES ('builtin.sofa', '基础沙发', 'furniture', 160, 80, 75, 'sofa',
    'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Crect x=%225%22 y=%2218%22 width=%2270%22 height=%2230%22 rx=%228%22 fill=%22%235b7287%22/%3E%3Cpath d=%22M14 34h52M13 48v6m54-6v6%22 stroke=%22%23334155%22 stroke-width=%224%22/%3E%3C/svg%3E')
ON CONFLICT DO NOTHING;

INSERT INTO furniture_types (id, name, category, width_cm, depth_cm, height_cm, icon_ref, image_ref, device_type_id)
SELECT 'builtin.lamp', '基础智能灯', 'lighting', 30, 30, 140, 'lamp',
    'data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 80 60%22%3E%3Cpath d=%22M32 8h16l10 25H22z%22 fill=%22%23f6d99a%22/%3E%3Cpath d=%22M40 33v20m-12 0h24%22 stroke=%22%23334155%22 stroke-width=%224%22/%3E%3C/svg%3E', id
FROM device_types WHERE id = 'builtin.light'
ON CONFLICT DO NOTHING;

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 2;
COMMIT;
PRAGMA foreign_keys = ON;
