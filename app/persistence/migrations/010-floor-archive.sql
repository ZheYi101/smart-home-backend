-- 归档的是楼层及其当时的几何、场景引用。原身份行和历史记录不删除。
BEGIN IMMEDIATE;
ALTER TABLE floors ADD COLUMN archived_at TEXT;
ALTER TABLE floors ADD COLUMN archive_json TEXT CHECK (
    (archive_json IS NULL AND archived_at IS NULL) OR
    (archived_at IS NOT NULL AND archive_json IS NOT NULL
        AND json_valid(archive_json) AND json_type(archive_json) = 'object')
);
DROP VIEW own_floors;
CREATE VIEW own_floors AS
    SELECT * FROM floors WHERE owner_id = current_owner() AND archived_at IS NULL;
PRAGMA user_version = 10;
COMMIT;
