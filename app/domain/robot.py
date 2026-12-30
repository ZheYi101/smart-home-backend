"""E2 可移动设备的领域类型。坐标沿用厘米、左上原点、X 向右、Y 向下。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RobotStatus = Literal["idle", "cleaning", "paused", "returning", "charging", "unreachable"]
RobotAction = Literal["start", "pause", "resume", "stop", "dock"]


class RobotModel(BaseModel):
    model_config = ConfigDict(alias_generator=lambda name: "".join(
        part if index == 0 else part.capitalize()
        for index, part in enumerate(name.split("_"))
    ), populate_by_name=True)


class GridPoint(RobotModel):
    x_cm: float
    y_cm: float


class TrailPoint(RobotModel):
    x_cm: float
    y_cm: float
    heading_deg: float
    at: str


class CoveragePlan(RobotModel):
    floor_id: str
    cell_cm: int
    columns: int
    rows: int
    free_cells: int
    reachable_cells: int
    unreachable_cells: int
    path: list[GridPoint] = Field(default_factory=list)
    coverage_percent: float = 0
    reachable: bool = True
    message: str = ""


class RobotState(RobotModel):
    device_id: str
    item_id: str
    floor_id: str
    name: str
    x_cm: float
    y_cm: float
    dock_x_cm: float | None = None
    dock_y_cm: float | None = None
    heading_deg: float = 0
    battery_percent: float = 100
    status: RobotStatus = "idle"
    coverage_percent: float = 0
    covered_cells: int = 0
    total_cells: int = 0
    path: list[GridPoint] = Field(default_factory=list)
    trail: list[TrailPoint] = Field(default_factory=list)
    message: str = ""
    version: int = 0
    updated_at: str = ""


class RobotList(RobotModel):
    items: list[RobotState] = Field(default_factory=list)


class RobotCommand(RobotModel):
    action: RobotAction


class RobotError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details
