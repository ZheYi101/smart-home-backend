-- 场景动作支持扫地机器人指令：放宽 scene_actions 的动作类型约束，历史动作原样保留。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TEMP TABLE migration_version_guard (version INTEGER CHECK (version = 13));
INSERT INTO migration_version_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_version_guard;

DROP VIEW IF EXISTS own_scene_actions;

ALTER TABLE scene_actions RENAME TO old_scene_actions;

CREATE TABLE scene_actions (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    scene_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    action_type TEXT NOT NULL CHECK (action_type IN ('device_command', 'dynamic_temperature', 'stop_temperature', 'robot_command')),
    device_id TEXT NOT NULL,
    capability_key TEXT,
    delay_ms INTEGER NOT NULL DEFAULT 0 CHECK (delay_ms >= 0),
    parameters_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(parameters_json) AND json_type(parameters_json) = 'object'),
    CHECK (action_type <> 'device_command' OR capability_key IS NOT NULL),
    PRIMARY KEY (owner_id, scene_id, position),
    FOREIGN KEY (owner_id, scene_id) REFERENCES scenes(owner_id, id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id)
) STRICT;

INSERT INTO scene_actions SELECT * FROM old_scene_actions;
DROP TABLE old_scene_actions;

CREATE INDEX scene_actions_device_idx ON scene_actions(owner_id, device_id);

CREATE VIEW own_scene_actions AS SELECT * FROM scene_actions WHERE owner_id = current_owner();

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;

PRAGMA user_version = 14;
COMMIT;
PRAGMA foreign_keys = ON;
