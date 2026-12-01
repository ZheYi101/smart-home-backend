from dataclasses import dataclass
from typing import Literal, Protocol


class DatabaseReadiness(Protocol):
    def is_ready(self) -> bool: ...


@dataclass(frozen=True)
class SystemHealth:
    status: Literal["ok", "unavailable"]
    database: Literal["ready", "unavailable"]


class GetSystemHealth:
    def __init__(self, database: DatabaseReadiness) -> None:
        self._database = database

    def execute(self) -> SystemHealth:
        if self._database.is_ready():
            return SystemHealth(status="ok", database="ready")
        return SystemHealth(status="unavailable", database="unavailable")
