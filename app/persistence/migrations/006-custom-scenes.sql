-- 保留原有场景 ID、动作、运行历史和关联的温控会话。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TEMP TABLE migration_version_guard (version INTEGER CHECK (version = 5));
INSERT INTO migration_version_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_version_guard;

CREATE TABLE scenes_new (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('home', 'away', 'sleep', 'custom')),
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    conditions_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(conditions_json) AND json_type(conditions_json) = 'object'),
    updated_at TEXT NOT NULL,
    use_default_actions INTEGER NOT NULL DEFAULT 0
        CHECK (use_default_actions IN (0, 1) AND (kind <> 'custom' OR use_default_actions = 0))
) STRICT;

INSERT INTO scenes_new (id, kind, name, enabled, conditions_json, updated_at, use_default_actions)
SELECT id, kind, name, enabled, conditions_json, updated_at, 1 FROM scenes;
DROP TABLE scenes;
ALTER TABLE scenes_new RENAME TO scenes;

CREATE UNIQUE INDEX scenes_preset_kind_idx ON scenes(kind) WHERE kind <> 'custom';

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 6;
COMMIT;
PRAGMA foreign_keys = ON;
