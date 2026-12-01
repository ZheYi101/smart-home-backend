from contextlib import closing
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 1
SCHEMA_PATH = Path(__file__).resolve().with_name("migrations") / "001-initial.sql"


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
            if self._schema_version(connection) == 0:
                try:
                    connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
                except sqlite3.Error:
                    connection.rollback()
                    # A concurrent startup may have finished the same migration.
                    if self._schema_version(connection) != SCHEMA_VERSION:
                        raise
            if self._schema_version(connection) != SCHEMA_VERSION:
                raise RuntimeError("SQLite 迁移版本与应用不匹配")
            connection.execute("SELECT revision FROM floors LIMIT 1").fetchone()

    def is_ready(self) -> bool:
        if not self._path.is_file():
            return False
        try:
            with closing(self.connect()) as connection:
                connection.execute("SELECT revision FROM floors LIMIT 1").fetchone()
                return self._schema_version(connection) == SCHEMA_VERSION
        except sqlite3.Error:
            return False

    @staticmethod
    def _schema_version(connection: sqlite3.Connection) -> int:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])
