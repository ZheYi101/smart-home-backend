from collections.abc import Iterator
from contextlib import closing, contextmanager
import logging
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import local

MIGRATION_DIR = Path(__file__).resolve().with_name("migrations")
MIGRATIONS = (
    MIGRATION_DIR / "001-initial.sql",
    MIGRATION_DIR / "002-home-layout.sql",
    MIGRATION_DIR / "003-catalog-metadata.sql",
    MIGRATION_DIR / "004-device-demo.sql",
    MIGRATION_DIR / "005-scenes-environment.sql",
    MIGRATION_DIR / "006-custom-scenes.sql",
    MIGRATION_DIR / "007-layout-json-rebuild.sql",
    MIGRATION_DIR / "008-account-ownership.sql",
    MIGRATION_DIR / "009-photo-templates.sql",
    MIGRATION_DIR / "010-floor-archive.sql",
    MIGRATION_DIR / "011-command-history.sql",
    MIGRATION_DIR / "012-room-automation.sql",
    MIGRATION_DIR / "013-robot-cleaning.sql",
    MIGRATION_DIR / "014-scene-robot-actions.sql",
    MIGRATION_DIR / "015-robot-runs.sql",
)
SCHEMA_VERSION = len(MIGRATIONS)


def install_defaults(db: sqlite3.Connection) -> None:
    """和账号在同一事务内落库，executescript 会隐式提交，需按完整 SQL 分句执行。"""
    statement = ""
    for line in (MIGRATION_DIR.parent / "account_defaults.sql").read_text(encoding="utf-8").splitlines():
        statement += line + "\n"
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise RuntimeError("账号初始数据脚本不完整")


class SQLiteDatabase:
    def __init__(self, path: Path, owner_id: str = "system-demo") -> None:
        self._path = path.resolve()
        self._owner_id = owner_id
        self._local = local()

    def for_owner(self, owner_id: str) -> "SQLiteDatabase":
        return SQLiteDatabase(self._path, owner_id)

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=5)
        try:
            connection.row_factory = sqlite3.Row
            connection.create_function("current_owner", 0, lambda: self._owner_id, deterministic=True)
            connection.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    @contextmanager
    def batch(self) -> Iterator[None]:
        """同一账号、同一线程批量联动期间仅复用空闲连接，不共享事务。

        各设备在等待确认时可交错执行。最后一组操作完成、失败或取消时立即释放。
        """
        pool = self._local
        pool.depth = getattr(pool, "depth", 0) + 1
        try:
            yield
        finally:
            pool.depth -= 1
            if pool.depth == 0 and getattr(pool, "idle", None) is not None:
                pool.idle.close()
                pool.idle = None

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        """只包裹同步数据库访问。嵌套调用另借连接，未提交的读写在归还前回滚。"""
        pool = self._local
        connection = getattr(pool, "idle", None) or self.connect()
        pool.idle = None
        try:
            yield connection
        finally:
            if getattr(pool, "depth", 0) and pool.idle is None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    connection.close()
                    raise
                pool.idle = connection
            else:
                connection.close()

    def initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            version_before = self._schema_version(connection)
            if 0 < version_before < SCHEMA_VERSION:
                self._backup_before_rebuild(connection, 7 if version_before < 7 else version_before + 1)
            for version, migration in enumerate(MIGRATIONS, start=1):
                if self._schema_version(connection) >= version:
                    continue
                try:
                    connection.executescript(migration.read_text(encoding="utf-8"))
                except sqlite3.Error:
                    connection.rollback()
                    # A concurrent startup may have finished the same migration.
                    if self._schema_version(connection) < version:
                        raise
                finally:
                    connection.execute("PRAGMA foreign_keys = ON")
            if self._schema_version(connection) != SCHEMA_VERSION:
                raise RuntimeError("SQLite 迁移版本与应用不匹配")
            # 联动时需连续写入多台设备。只在本地库完成迁移后切换日志，不降低同步等级。
            connection.execute("PRAGMA journal_mode = WAL").fetchone()
            connection.execute("SELECT revision FROM floors LIMIT 1").fetchone()
            connection.execute("SELECT revision FROM homes LIMIT 1").fetchone()

            # 旧成员保留原密码，拥有独立的空白住宅。事务中断时下次启动可安全重试。
            members = connection.execute("SELECT id FROM users WHERE role='member'").fetchall()
            for member in members:
                with closing(self.for_owner(member[0]).connect()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("UPDATE users SET role='admin' WHERE id=? AND role='member'",
                                  (member[0],)).rowcount:
                        install_defaults(db)

    def _backup_before_rebuild(self, source: sqlite3.Connection, version: int) -> None:
        # SQLite 的在线备份会包含 WAL 中已提交的数据。失败时不执行破坏性迁移。
        with NamedTemporaryFile(dir=self._path.parent, prefix=f"{self._path.name}.pre{version:03}-",
                                suffix=".sqlite3", delete=False) as file:
            path = Path(file.name)
        try:
            with closing(sqlite3.connect(path)) as backup:
                source.backup(backup)
                if backup.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise RuntimeError(f"迁移 {version:03} 前的数据库备份校验失败")
        except Exception:
            path.unlink(missing_ok=True)
            raise
        logging.getLogger(__name__).warning("迁移 %03d 前，原数据库已备份到 %s", version, path)

    def is_ready(self) -> bool:
        if not self._path.is_file():
            return False
        try:
            with closing(self.connect()) as connection:
                connection.execute("SELECT revision FROM floors LIMIT 1").fetchone()
                connection.execute("SELECT revision FROM homes LIMIT 1").fetchone()
                return self._schema_version(connection) == SCHEMA_VERSION
        except sqlite3.Error:
            return False

    @staticmethod
    def _schema_version(connection: sqlite3.Connection) -> int:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])
