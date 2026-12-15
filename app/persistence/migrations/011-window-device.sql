-- 普通窗户也能通过电动窗能力开合：补齐模板的设备类型，并为已保存的窗户补建设备。
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

UPDATE item_types
SET device_type_id = 'builtin.motorized-window'
WHERE id = 'builtin.window' AND device_type_id IS NULL;

INSERT INTO devices (owner_id, id, item_id, device_type_id, online, state_json, version, updated_at)
SELECT i.owner_id, lower(hex(randomblob(16))), i.id, 'builtin.motorized-window', 1,
       '{"opening":0,"locked":false}', 1,
       strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
FROM items AS i
WHERE i.element_kind = 'window'
  AND i.item_type_id = 'builtin.window'
  AND i.archived_at IS NULL
  AND NOT EXISTS (
    SELECT 1 FROM devices AS d
    WHERE d.owner_id = i.owner_id AND d.item_id = i.id
  );

PRAGMA user_version = 11;
COMMIT;
PRAGMA foreign_keys = ON;
