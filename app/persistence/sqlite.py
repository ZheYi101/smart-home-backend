from contextlib import closing
import logging
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

MIGRATION_DIR = Path(__file__).resolve().with_name("migrations")
MIGRATIONS = (
    MIGRATION_DIR / "001-initial.sql",
    MIGRATION_DIR / "002-home-layout.sql",
    MIGRATION_DIR / "003-catalog-metadata.sql",
    MIGRATION_DIR / "004-device-demo.sql",
    MIGRATION_DIR / "005-scenes-environment.sql",
    MIGRATION_DIR / "006-custom-scenes.sql",
    MIGRATION_DIR / "007-layout-json-rebuild.sql",
)
SCHEMA_VERSION = len(MIGRATIONS)


class SQLiteDatabase:
    def __init__(self, path: Path) -> None:
        self._path = path.resolve()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=5)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            version_before = self._schema_version(connection)
            if 0 < version_before < 7:
                self._backup_before_rebuild(connection)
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
            connection.execute("SELECT revision FROM floors LIMIT 1").fetchone()
            connection.execute("SELECT revision FROM homes LIMIT 1").fetchone()

    def _backup_before_rebuild(self, source: sqlite3.Connection) -> None:
        # SQLite 的在线备份会包含 WAL 中已提交的数据。失败时不执行破坏性迁移。
        with NamedTemporaryFile(dir=self._path.parent, prefix=f"{self._path.name}.pre007-",
                                suffix=".sqlite3", delete=False) as file:
            path = Path(file.name)
        try:
            with closing(sqlite3.connect(path)) as backup:
                source.backup(backup)
                if backup.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise RuntimeError("迁移 007 前的数据库备份校验失败")
        except Exception:
            path.unlink(missing_ok=True)
            raise
        logging.getLogger(__name__).warning("迁移 007 将重建开发库，原数据库已备份到 %s", path)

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
