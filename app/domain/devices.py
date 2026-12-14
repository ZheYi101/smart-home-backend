from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

CommandStatus = Literal["pending", "running", "succeeded", "failed", "timed_out"]


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DeviceModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class DeviceSnapshot(DeviceModel):
    device_id: str
    item_id: str
    floor_id: str
    room_id: str | None = None
    type_id: str
    name: str
    online: bool
    values: dict[str, object]
    version: int
    updated_at: str


class CommandRecord(DeviceModel):
    actor_id: str | None = Field(default=None, exclude=True)
    source: str = Field(default="manual", exclude=True)
    request_id: str
    device_id: str
    capability: str
    value: object
    status: CommandStatus
    reason: str | None = None


class CommandView(DeviceModel):
    request_id: str
    device_id: str
    status: CommandStatus
    capability: str | None = None
    value: object | None = None
    reason: str | None = None


class CommandSubmit(DeviceModel):
    command: CommandView
    created: bool


class HistoryEntry(DeviceModel):
    version: int
    observed_at: str
    online: bool
    values: dict[str, object]


class HistoryView(DeviceModel):
    items: list[HistoryEntry]


class DeviceList(DeviceModel):
    items: list[DeviceSnapshot]


class CommandRequest(DeviceModel):
    request_id: str
    capability: str
    value: object


class OnlineRequest(DeviceModel):
    online: bool


class FaultRequest(DeviceModel):
    fail_next: bool = False
    delay_ms: int = Field(default=0, ge=0, le=60000)


class DeviceError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details
