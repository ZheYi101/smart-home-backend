-- 每个房间独立启用。沿用环境样本、设备命令及状态历史，旧房间默认只记录读数。
BEGIN IMMEDIATE;
ALTER TABLE rooms ADD COLUMN automation_json TEXT NOT NULL DEFAULT '{}'
    CHECK (json_valid(automation_json) AND json_type(automation_json) = 'object');
ALTER TABLE environment_samples ADD COLUMN automation_runs_json TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(automation_runs_json) AND json_type(automation_runs_json) = 'array');
ALTER TABLE device_commands ADD COLUMN environment_sample_id INTEGER REFERENCES environment_samples(id);
ALTER TABLE devices ADD COLUMN resumed_version INTEGER NOT NULL DEFAULT 0
    CHECK (resumed_version >= 0 AND resumed_version <= version);

-- 试用过早期窗户分支的副本也可能处于 v11。保留其既有设备，补齐索引。
CREATE INDEX IF NOT EXISTS history_command_idx ON device_state_history(owner_id, device_id, command_request_id);
CREATE INDEX commands_manual_idx ON device_commands(owner_id, device_id, status, finished_at DESC)
    WHERE source = 'manual';
PRAGMA user_version = 12;
COMMIT;
