from contextlib import closing
from pathlib import Path
import sqlite3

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
