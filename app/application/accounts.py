import hashlib
import secrets

from app.domain.accounts import AccessError, Principal
from app.persistence.accounts import SQLiteAccounts

LIFETIME = 12 * 60 * 60


def password_hash(password: str, salt: bytes) -> str:
    derived = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1,
                             maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt-v1${salt.hex()}${derived.hex()}"


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    def __init__(self, repository: SQLiteAccounts):
        self.repository = repository

    def create(self, username: str, password: str, *, first_admin: bool = False) -> Principal:
        if len(password.strip()) < 10:
            raise AccessError("SHORT_PASSWORD", "密码至少需要 10 个字符", 422)
        return self.repository.create(username, password_hash(password, secrets.token_bytes(16)),
                                      first_admin=first_admin)

    def login(self, username: str, password: str) -> Principal:
        found = self.repository.credentials(username)
        encoded = found[1] if found else ""
        parts = encoded.split("$")
        try:
            salt = bytes.fromhex(parts[1]) if len(parts) == 3 else b""
        except ValueError:
            salt = b""
        derived = password_hash(password, salt if len(salt) == 16 else bytes(16))
        if not found or not secrets.compare_digest(derived.encode(), encoded.encode()):
            raise AccessError("LOGIN_FAILED", "用户名或密码错误")
        return found[0]

    def issue(self, principal: Principal) -> str:
        token = secrets.token_urlsafe(32)
        self.repository.issue(principal.id, digest(token), LIFETIME)
        return token

    def user(self, token: str | None) -> Principal | None:
        return self.repository.resolve(digest(token)) if token else None

    def logout(self, token: str | None) -> None:
        if token:
            self.repository.revoke(digest(token))
