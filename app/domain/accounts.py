from typing import Literal

from pydantic import BaseModel


class Principal(BaseModel):
    id: str
    username: str
    role: Literal["admin", "member"]


class AccessError(Exception):
    def __init__(self, code: str, message: str, status: int = 401):
        super().__init__(message)
        self.code = code
        self.status = status
