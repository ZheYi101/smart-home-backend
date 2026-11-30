-- SQLite design draft. Apply to a new database for design validation only.
-- The application enables foreign keys on each connection.
PRAGMA foreign_keys = ON;

BEGIN;

CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'member')),
    password_hash TEXT NOT NULL,
    disabled INTEGER NOT NULL DEFAULT 0 CHECK (disabled IN (0, 1))
) STRICT;

CREATE TABLE sessions (
    token_digest TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL,
    revoked_at TEXT
) STRICT;

CREATE TABLE floors (
    id TEXT PRIMARY KEY,
    singleton INTEGER NOT NULL DEFAULT 1 UNIQUE CHECK (singleton = 1),
    name TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0 CHECK (revision >= 0),
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE rooms (
    id TEXT PRIMARY KEY,
    floor_id TEXT NOT NULL REFERENCES floors(id),
    name TEXT NOT NULL,
    boundary_json TEXT NOT NULL CHECK (json_valid(boundary_json) AND json_type(boundary_json) = 'array'),
    archived_at TEXT,
    UNIQUE (floor_id, id)
) STRICT;

CREATE TABLE walls (
    id TEXT PRIMARY KEY,
    floor_id TEXT NOT NULL REFERENCES floors(id),
    x1_cm REAL NOT NULL,
    y1_cm REAL NOT NULL,
    x2_cm REAL NOT NULL,
    y2_cm REAL NOT NULL,
    thickness_cm REAL NOT NULL CHECK (thickness_cm > 0),
    height_cm REAL NOT NULL CHECK (height_cm > 0),
    CHECK (x1_cm <> x2_cm OR y1_cm <> y2_cm)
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

CREATE TABLE furniture_types (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    width_cm REAL NOT NULL CHECK (width_cm > 0),
    depth_cm REAL NOT NULL CHECK (depth_cm > 0),
    height_cm REAL NOT NULL CHECK (height_cm > 0),
    icon_ref TEXT NOT NULL,
    image_ref TEXT NOT NULL CHECK (length(trim(image_ref)) > 0),
    config_schema_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(config_schema_json) AND json_type(config_schema_json) = 'object'),
    device_type_id TEXT REFERENCES device_types(id)
) STRICT;

CREATE TABLE items (
    id TEXT PRIMARY KEY,
    floor_id TEXT NOT NULL,
    room_id TEXT NOT NULL,
    furniture_type_id TEXT NOT NULL REFERENCES furniture_types(id),
    name TEXT NOT NULL,
    x_cm REAL NOT NULL,
    y_cm REAL NOT NULL,
    rotation_deg REAL NOT NULL DEFAULT 0 CHECK (rotation_deg >= 0 AND rotation_deg < 360),
    width_cm REAL NOT NULL CHECK (width_cm > 0),
    depth_cm REAL NOT NULL CHECK (depth_cm > 0),
    height_cm REAL NOT NULL CHECK (height_cm > 0),
    properties_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(properties_json) AND json_type(properties_json) = 'object'),
    archived_at TEXT,
    FOREIGN KEY (floor_id, room_id) REFERENCES rooms(floor_id, id)
) STRICT;

CREATE TABLE devices (
    id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL UNIQUE REFERENCES items(id),
    device_type_id TEXT NOT NULL REFERENCES device_types(id),
    online INTEGER NOT NULL DEFAULT 0 CHECK (online IN (0, 1)),
    state_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(state_json) AND json_type(state_json) = 'object'),
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    updated_at TEXT NOT NULL,
    archived_at TEXT
) STRICT;

CREATE TABLE device_commands (
    device_id TEXT NOT NULL REFERENCES devices(id),
    request_id TEXT NOT NULL,
    actor_id TEXT REFERENCES users(id),
    source TEXT NOT NULL CHECK (source IN ('manual', 'scene', 'temperature')),
    capability_key TEXT NOT NULL,
    value_json TEXT NOT NULL CHECK (json_valid(value_json)),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'timed_out')),
    reason TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    PRIMARY KEY (device_id, request_id)
) STRICT;

CREATE TABLE device_state_history (
    device_id TEXT NOT NULL REFERENCES devices(id),
    version INTEGER NOT NULL CHECK (version >= 0),
    observed_at TEXT NOT NULL,
    online INTEGER NOT NULL CHECK (online IN (0, 1)),
    state_json TEXT NOT NULL CHECK (json_valid(state_json) AND json_type(state_json) = 'object'),
    command_request_id TEXT,
    PRIMARY KEY (device_id, version),
    FOREIGN KEY (device_id, command_request_id) REFERENCES device_commands(device_id, request_id)
) STRICT;

CREATE TABLE environment_samples (
    id INTEGER PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id),
    observed_at TEXT NOT NULL,
    indoor_c REAL,
    outdoor_c REAL,
    humidity_percent REAL CHECK (humidity_percent BETWEEN 0 AND 100),
    illuminance_lux REAL CHECK (illuminance_lux >= 0),
    occupied INTEGER CHECK (occupied IN (0, 1)),
    source TEXT NOT NULL
) STRICT;

CREATE TABLE scenes (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL UNIQUE CHECK (kind IN ('home', 'away', 'sleep')),
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    conditions_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(conditions_json) AND json_type(conditions_json) = 'object'),
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE scene_actions (
    scene_id TEXT NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 0),
    action_type TEXT NOT NULL CHECK (action_type IN ('device_command', 'dynamic_temperature', 'stop_temperature')),
    device_id TEXT NOT NULL REFERENCES devices(id),
    capability_key TEXT,
    delay_ms INTEGER NOT NULL DEFAULT 0 CHECK (delay_ms >= 0),
    parameters_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(parameters_json) AND json_type(parameters_json) = 'object'),
    CHECK (action_type <> 'device_command' OR capability_key IS NOT NULL),
    PRIMARY KEY (scene_id, position)
) STRICT;

CREATE TABLE scene_runs (
    id TEXT PRIMARY KEY,
    scene_id TEXT NOT NULL REFERENCES scenes(id),
    request_id TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'partial', 'failed', 'skipped')),
    version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
    config_snapshot_json TEXT NOT NULL CHECK (json_valid(config_snapshot_json) AND json_type(config_snapshot_json) = 'object'),
    context_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(context_json) AND json_type(context_json) = 'object'),
    reason TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    UNIQUE (scene_id, request_id)
) STRICT;

CREATE TABLE scene_run_steps (
    run_id TEXT NOT NULL REFERENCES scene_runs(id),
    position INTEGER NOT NULL CHECK (position >= 0),
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'timed_out', 'skipped')),
    reason TEXT,
    details_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details_json) AND json_type(details_json) = 'object'),
    finished_at TEXT,
    PRIMARY KEY (run_id, position)
) STRICT;

CREATE TABLE temperature_sessions (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(id),
    run_id TEXT NOT NULL REFERENCES scene_runs(id),
    room_id TEXT NOT NULL REFERENCES rooms(id),
    mode TEXT NOT NULL CHECK (mode IN ('cool', 'heat')),
    target_c REAL NOT NULL,
    calculation_json TEXT NOT NULL CHECK (json_valid(calculation_json) AND json_type(calculation_json) = 'object'),
    started_at TEXT NOT NULL,
    ended_at TEXT
) STRICT;

CREATE INDEX sessions_user_idx ON sessions(user_id);
CREATE INDEX walls_floor_idx ON walls(floor_id);
CREATE INDEX items_active_room_idx ON items(floor_id, room_id) WHERE archived_at IS NULL;
CREATE INDEX items_furniture_type_idx ON items(furniture_type_id);
CREATE INDEX commands_status_date_idx ON device_commands(status, created_at);
CREATE INDEX state_history_time_idx ON device_state_history(device_id, observed_at, version);
CREATE INDEX env_room_time_idx ON environment_samples(room_id, observed_at DESC, id DESC);
CREATE INDEX scene_actions_device_idx ON scene_actions(device_id);
CREATE INDEX scene_runs_time_idx ON scene_runs(created_at DESC);
CREATE UNIQUE INDEX temperature_one_active_idx ON temperature_sessions(device_id) WHERE ended_at IS NULL;

COMMIT;
