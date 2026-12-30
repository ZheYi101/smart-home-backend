-- 由设备命令追溯状态版本，避免手动接管检查逐条扫描设备的全部历史。
BEGIN IMMEDIATE;
CREATE INDEX history_command_idx ON device_state_history(owner_id, device_id, command_request_id);
PRAGMA user_version = 11;
COMMIT;
