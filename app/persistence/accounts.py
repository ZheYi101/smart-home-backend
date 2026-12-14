from contextlib import closing
from datetime import UTC, datetime, timedelta
import sqlite3
from uuid import uuid4

from app.domain.accounts import AccessError, Principal
from app.persistence.sqlite import SQLiteDatabase


class SQLiteAccounts:
    def __init__(self, database: SQLiteDatabase):
        self._database = database

    @staticmethod
    def _needs_setup(db: sqlite3.Connection) -> bool:
        # 迁移保留的 system-demo 仅用于历史记录，不能用于登录。
        return db.execute(
            "SELECT 1 FROM users WHERE role='admin' AND id <> 'system-demo' LIMIT 1"
        ).fetchone() is None

    def needs_setup(self) -> bool:
        with closing(self._database.connect()) as db:
            return self._needs_setup(db)

    def create(self, username: str, password_hash: str, *, first_admin: bool) -> Principal:
        role = "admin" if first_admin else "member"
        principal = Principal(id=uuid4().hex, username=username, role=role)
        with closing(self._database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if first_admin and not self._needs_setup(db):
                raise AccessError("ALREADY_CONFIGURED", "管理员已创建，请登录", 409)
            try:
                db.execute("""
                    INSERT INTO users (id, username, display_name, role, password_hash)
                    VALUES (?, ?, ?, ?, ?)
                """, (principal.id, username, username, role, password_hash))
            except sqlite3.IntegrityError as error:
                raise AccessError("NAME_IN_USE", "该用户名已被使用", 409) from error
        return principal

    def credentials(self, username: str) -> tuple[Principal, str] | None:
        with closing(self._database.connect()) as db:
            row = db.execute("""
                SELECT id, username, role, password_hash FROM users
                WHERE username=? AND disabled=0 AND id <> 'system-demo'
            """, (username,)).fetchone()
            return (Principal(**dict(row)), row["password_hash"]) if row else None

    def issue(self, user_id: str, digest: str, lifetime: int) -> None:
        now = datetime.now(UTC)
        with closing(self._database.connect()) as db, db:
            db.execute("DELETE FROM sessions WHERE expires_at <= ? OR revoked_at IS NOT NULL",
                       (now.isoformat(),))
            db.execute("INSERT INTO sessions (user_id, token_digest, expires_at) VALUES (?, ?, ?)",
                       (user_id, digest, (now + timedelta(seconds=lifetime)).isoformat()))

    def resolve(self, digest: str) -> Principal | None:
        with closing(self._database.connect()) as db:
            row = db.execute("""
                SELECT u.id, u.username, u.role FROM sessions s JOIN users u ON s.user_id=u.id
                WHERE s.token_digest=? AND s.revoked_at IS NULL AND s.expires_at>?
                  AND u.disabled=0 AND u.id <> 'system-demo'
            """, (digest, datetime.now(UTC).isoformat())).fetchone()
            return Principal(**dict(row)) if row else None

    def revoke(self, digest: str) -> None:
        with closing(self._database.connect()) as db, db:
            db.execute("UPDATE sessions SET revoked_at=? WHERE token_digest=?",
                       (datetime.now(UTC).isoformat(), digest))
