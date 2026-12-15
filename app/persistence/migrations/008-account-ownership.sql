-- 原库的管理员保留整套住宅。用户、会话和历史操作者的 id 继续有效。
-- 每个账号都有自己的局部标识空间（包括 home、预设场景和内置模板）。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;
CREATE TEMP TABLE migration_version_guard (version INTEGER CHECK (version = 7));
INSERT INTO migration_version_guard SELECT user_version FROM pragma_user_version;
DROP TABLE migration_version_guard;

CREATE TEMP TABLE legacy_owner AS
SELECT coalesce((SELECT id FROM users WHERE role = 'admin' AND id <> 'system-demo'
                 ORDER BY rowid LIMIT 1), 'system-demo') AS id;
-- 登录权限已改变，旧页面需要重新登录，避免提交升级前的共享草稿。
DELETE FROM sessions;

ALTER TABLE homes RENAME TO old_homes;
ALTER TABLE floors RENAME TO old_floors;
ALTER TABLE rooms RENAME TO old_rooms;
ALTER TABLE device_types RENAME TO old_device_types;
ALTER TABLE device_capabilities RENAME TO old_device_capabilities;
ALTER TABLE item_types RENAME TO old_item_types;
ALTER TABLE items RENAME TO old_items;
ALTER TABLE devices RENAME TO old_devices;
ALTER TABLE device_commands RENAME TO old_device_commands;
ALTER TABLE device_state_history RENAME TO old_device_state_history;
ALTER TABLE environment_samples RENAME TO old_environment_samples;
ALTER TABLE scenes RENAME TO old_scenes;
ALTER TABLE scene_actions RENAME TO old_scene_actions;
ALTER TABLE scene_runs RENAME TO old_scene_runs;
ALTER TABLE scene_run_steps RENAME TO old_scene_run_steps;
ALTER TABLE temperature_sessions RENAME TO old_temperature_sessions;

CREATE TABLE homes (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    layout_json TEXT NOT NULL CHECK (json_valid(layout_json) AND json_type(layout_json) = 'object'),
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id)
) STRICT;

CREATE TABLE floors (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    home_id TEXT NOT NULL,
    name TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, home_id) REFERENCES homes(owner_id, id)
) STRICT;

CREATE TABLE rooms (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    room_type TEXT NOT NULL DEFAULT 'other',
    archived_at TEXT,
    PRIMARY KEY (owner_id, id)
) STRICT;

CREATE TABLE device_types (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, name)
) STRICT;

CREATE TABLE device_capabilities (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    device_type_id TEXT NOT NULL,
    capability_key TEXT NOT NULL,
    value_type TEXT NOT NULL CHECK (value_type IN ('boolean', 'number', 'enum')),
    writable INTEGER NOT NULL CHECK (writable IN (0, 1)),
    unit TEXT,
    constraints_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(constraints_json) AND json_type(constraints_json) = 'object'),
    default_json TEXT NOT NULL CHECK (json_valid(default_json)),
    PRIMARY KEY (owner_id, device_type_id, capability_key),
    FOREIGN KEY (owner_id, device_type_id) REFERENCES device_types(owner_id, id)
) STRICT;

CREATE TABLE item_types (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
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
    device_type_id TEXT,
    UNIQUE (owner_id, id, element_kind),
    UNIQUE (owner_id, element_kind, name),
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, device_type_id) REFERENCES device_types(owner_id, id)
) STRICT;

CREATE TABLE items (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    element_kind TEXT NOT NULL CHECK (element_kind IN ('item', 'doorway', 'window')),
    item_type_id TEXT NOT NULL,
    name TEXT NOT NULL,
    properties_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(properties_json) AND json_type(properties_json) = 'object'),
    anchor_type TEXT NOT NULL CHECK (anchor_type IN ('floor', 'wall', 'ceiling')),
    archived_at TEXT,
    FOREIGN KEY (owner_id, item_type_id, element_kind) REFERENCES item_types(owner_id, id, element_kind),
    PRIMARY KEY (owner_id, id)
) STRICT;

CREATE TABLE devices (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    device_type_id TEXT NOT NULL,
    online INTEGER NOT NULL DEFAULT 0 CHECK (online IN (0, 1)),
    state_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state_json) AND json_type(state_json) = 'object'),
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    updated_at TEXT NOT NULL,
    archived_at TEXT,
    PRIMARY KEY (owner_id, id),
    UNIQUE (owner_id, item_id),
    FOREIGN KEY (owner_id, item_id) REFERENCES items(owner_id, id),
    FOREIGN KEY (owner_id, device_type_id) REFERENCES device_types(owner_id, id)
) STRICT;

CREATE TABLE device_commands (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    device_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    actor_id TEXT REFERENCES users(id),
    source TEXT NOT NULL CHECK (source IN ('manual', 'scene', 'temperature')),
    capability_key TEXT NOT NULL,
    value_json TEXT NOT NULL CHECK (json_valid(value_json)),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'timed_out')),
    reason TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    PRIMARY KEY (owner_id, device_id, request_id),
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id)
) STRICT;

CREATE TABLE device_state_history (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    device_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 0),
    observed_at TEXT NOT NULL,
    online INTEGER NOT NULL CHECK (online IN (0, 1)),
    state_json TEXT NOT NULL CHECK (json_valid(state_json) AND json_type(state_json) = 'object'),
    command_request_id TEXT,
    PRIMARY KEY (owner_id, device_id, version),
    FOREIGN KEY (owner_id, device_id, command_request_id) REFERENCES device_commands(owner_id, device_id, request_id),
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id)
) STRICT;

CREATE TABLE environment_samples (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id INTEGER PRIMARY KEY,
    room_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    indoor_c REAL,
    outdoor_c REAL,
    humidity_percent REAL CHECK (humidity_percent BETWEEN 0 AND 100),
    illuminance_lux REAL CHECK (illuminance_lux >= 0),
    occupied INTEGER CHECK (occupied IN (0, 1)),
    source TEXT NOT NULL,
    season TEXT
    CHECK (season IS NULL OR season IN ('summer', 'winter', 'transition')),
    FOREIGN KEY (owner_id, room_id) REFERENCES rooms(owner_id, id)
) STRICT;

CREATE TABLE scenes (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('home', 'away', 'sleep', 'custom')),
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    conditions_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(conditions_json) AND json_type(conditions_json) = 'object'),
    updated_at TEXT NOT NULL,
    use_default_actions INTEGER NOT NULL DEFAULT 0
        CHECK (use_default_actions IN (0, 1) AND (kind <> 'custom' OR use_default_actions = 0)),
    PRIMARY KEY (owner_id, id)
) STRICT;

CREATE TABLE scene_actions (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    scene_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    action_type TEXT NOT NULL CHECK (action_type IN ('device_command', 'dynamic_temperature', 'stop_temperature')),
    device_id TEXT NOT NULL,
    capability_key TEXT,
    delay_ms INTEGER NOT NULL DEFAULT 0 CHECK (delay_ms >= 0),
    parameters_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(parameters_json) AND json_type(parameters_json) = 'object'),
    CHECK (action_type <> 'device_command' OR capability_key IS NOT NULL),
    PRIMARY KEY (owner_id, scene_id, position),
    FOREIGN KEY (owner_id, scene_id) REFERENCES scenes(owner_id, id) ON DELETE CASCADE,
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id)
) STRICT;

CREATE TABLE scene_runs (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'partial', 'failed', 'skipped')),
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    config_snapshot_json TEXT NOT NULL CHECK (json_valid(config_snapshot_json) AND json_type(config_snapshot_json) = 'object'),
    context_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(context_json) AND json_type(context_json) = 'object'),
    reason TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (owner_id, scene_id, request_id),
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, scene_id) REFERENCES scenes(owner_id, id)
) STRICT;

CREATE TABLE scene_run_steps (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    run_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'timed_out', 'skipped')),
    reason TEXT,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json) AND json_type(details_json) = 'object'),
    finished_at TEXT,
    PRIMARY KEY (owner_id, run_id, position),
    FOREIGN KEY (owner_id, run_id) REFERENCES scene_runs(owner_id, id)
) STRICT;

CREATE TABLE temperature_sessions (
    owner_id TEXT NOT NULL DEFAULT (current_owner()) REFERENCES users(id),
    id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    room_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('cool', 'heat')),
    target_c REAL NOT NULL,
    calculation_json TEXT NOT NULL CHECK (json_valid(calculation_json) AND json_type(calculation_json) = 'object'),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    PRIMARY KEY (owner_id, id),
    FOREIGN KEY (owner_id, device_id) REFERENCES devices(owner_id, id),
    FOREIGN KEY (owner_id, run_id) REFERENCES scene_runs(owner_id, id),
    FOREIGN KEY (owner_id, room_id) REFERENCES rooms(owner_id, id)
) STRICT;

INSERT INTO homes SELECT legacy_owner.id, h.id, h.name, h.layout_json, h.revision
FROM legacy_owner CROSS JOIN old_homes AS h;
INSERT INTO floors SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_floors AS t;
INSERT INTO rooms SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_rooms AS t;
INSERT INTO device_types SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_device_types AS t;
INSERT INTO device_capabilities SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_device_capabilities AS t;
INSERT INTO item_types SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_item_types AS t;
INSERT INTO items SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_items AS t;
INSERT INTO devices SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_devices AS t;
INSERT INTO device_commands SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_device_commands AS t;
INSERT INTO device_state_history SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_device_state_history AS t;
INSERT INTO environment_samples SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_environment_samples AS t;
INSERT INTO scenes SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_scenes AS t;
INSERT INTO scene_actions SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_scene_actions AS t;
INSERT INTO scene_runs SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_scene_runs AS t;
INSERT INTO scene_run_steps SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_scene_run_steps AS t;
INSERT INTO temperature_sessions SELECT legacy_owner.id, t.* FROM legacy_owner CROSS JOIN old_temperature_sessions AS t;

DROP TABLE old_temperature_sessions;
DROP TABLE old_scene_run_steps;
DROP TABLE old_scene_runs;
DROP TABLE old_scene_actions;
DROP TABLE old_scenes;
DROP TABLE old_environment_samples;
DROP TABLE old_device_state_history;
DROP TABLE old_device_commands;
DROP TABLE old_devices;
DROP TABLE old_items;
DROP TABLE old_item_types;
DROP TABLE old_device_capabilities;
DROP TABLE old_device_types;
DROP TABLE old_rooms;
DROP TABLE old_floors;
DROP TABLE old_homes;
DROP TABLE legacy_owner;

CREATE INDEX commands_status_date_idx ON device_commands(owner_id, status, created_at);
CREATE INDEX state_history_time_idx ON device_state_history(owner_id, device_id, observed_at, version);
CREATE INDEX env_room_time_idx ON environment_samples(owner_id, room_id, observed_at DESC, id DESC);
CREATE INDEX scene_actions_device_idx ON scene_actions(owner_id, device_id);
CREATE INDEX scene_runs_time_idx ON scene_runs(owner_id, created_at DESC);
CREATE UNIQUE INDEX temperature_one_active_idx ON temperature_sessions(owner_id, device_id) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX scenes_preset_kind_idx ON scenes(owner_id, kind) WHERE kind <> 'custom';
CREATE INDEX item_types_catalog_idx ON item_types(owner_id, element_kind, category, name);
CREATE INDEX items_type_idx ON items(owner_id, item_type_id, element_kind);

-- 业务仓储只从这些视图读取。current_owner 绑定到本次操作的连接，与请求参数无关。
CREATE VIEW own_homes AS SELECT * FROM homes WHERE owner_id = current_owner();
CREATE VIEW own_floors AS SELECT * FROM floors WHERE owner_id = current_owner();
CREATE VIEW own_rooms AS SELECT * FROM rooms WHERE owner_id = current_owner();
CREATE VIEW own_device_types AS SELECT * FROM device_types WHERE owner_id = current_owner();
CREATE VIEW own_device_capabilities AS SELECT * FROM device_capabilities WHERE owner_id = current_owner();
CREATE VIEW own_item_types AS SELECT * FROM item_types WHERE owner_id = current_owner();
CREATE VIEW own_items AS SELECT * FROM items WHERE owner_id = current_owner();
CREATE VIEW own_devices AS SELECT * FROM devices WHERE owner_id = current_owner();
CREATE VIEW own_device_commands AS SELECT * FROM device_commands WHERE owner_id = current_owner();
CREATE VIEW own_device_state_history AS SELECT * FROM device_state_history WHERE owner_id = current_owner();
CREATE VIEW own_environment_samples AS SELECT * FROM environment_samples WHERE owner_id = current_owner();
CREATE VIEW own_scenes AS SELECT * FROM scenes WHERE owner_id = current_owner();
CREATE VIEW own_scene_actions AS SELECT * FROM scene_actions WHERE owner_id = current_owner();
CREATE VIEW own_scene_runs AS SELECT * FROM scene_runs WHERE owner_id = current_owner();
CREATE VIEW own_scene_run_steps AS SELECT * FROM scene_run_steps WHERE owner_id = current_owner();
CREATE VIEW own_temperature_sessions AS SELECT * FROM temperature_sessions WHERE owner_id = current_owner();

CREATE TEMP TABLE migration_foreign_keys (violations INTEGER CHECK (violations = 0));
INSERT INTO migration_foreign_keys SELECT count(*) FROM pragma_foreign_key_check;
DROP TABLE migration_foreign_keys;
PRAGMA user_version = 8;
COMMIT;
PRAGMA foreign_keys = ON;
