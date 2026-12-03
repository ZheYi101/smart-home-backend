-- SQLite 迁移 006，允许创建自定义场景，同时保留三个预设类型的唯一性。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TABLE scenes_new (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('home', 'away', 'sleep', 'custom')),
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    conditions_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(conditions_json) AND json_type(conditions_json) = 'object'),
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO scenes_new (id, kind, name, enabled, conditions_json, updated_at)
SELECT id, kind, name, enabled, conditions_json, updated_at FROM scenes;

DROP TABLE scenes;
ALTER TABLE scenes_new RENAME TO scenes;

CREATE UNIQUE INDEX scenes_preset_kind_idx
    ON scenes(kind) WHERE kind IN ('home', 'away', 'sleep');

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 6;
COMMIT;
PRAGMA foreign_keys = ON;
