-- SQLite 迁移 004，为演示环境启用设备在线状态并收尾中断命令。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

UPDATE devices SET online = 1 WHERE archived_at IS NULL;

UPDATE device_commands
SET status = 'failed',
    reason = '服务重启中断',
    finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE status IN ('pending', 'running');

PRAGMA user_version = 4;
COMMIT;
PRAGMA foreign_keys = ON;
