"""E2 可移动设备的领域类型。坐标沿用厘米、左上原点、X 向右、Y 向下。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

RobotStatus = Literal["idle", "cleaning", "paused", "returning", "charging", "unreachable"]
RobotAction = Literal["start", "pause", "resume", "stop", "dock"]
DEFAULT_CELL_CM = 25


class RobotModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class GridPoint(RobotModel):
    x_cm: float
    y_cm: float


class TrailPoint(RobotModel):
    x_cm: float
    y_cm: float
    heading_deg: float
    at: str


class RobotZone(RobotModel):
    """画布上框出的矩形清扫区域，左上角原点。"""

    x_cm: float
    y_cm: float
    width_cm: float = Field(gt=0)
    depth_cm: float = Field(gt=0)


class RobotScope(RobotModel):
    """一次清扫的范围：按房间或按区域；两者都为空表示整层。"""

    room_ids: list[str] = Field(default_factory=list)
    zone: RobotZone | None = None

    @property
    def is_empty(self) -> bool:
        return not self.room_ids and self.zone is None


class CoveragePlan(RobotModel):
    floor_id: str
    cell_cm: int
    columns: int
    rows: int
    free_cells: int
    reachable_cells: int
    unreachable_cells: int
    target_cells: int = 0
    path: list[GridPoint] = Field(default_factory=list)
    # 与 path 对齐：该点是否首次覆盖一个目标格。只供用例层推进覆盖率，不进接口响应。
    marks: list[bool] = Field(default_factory=list, exclude=True)
    coverage_percent: float = 0
    reachable: bool = True
    message: str = ""
    scope: RobotScope | None = None
    # 规划时关着的智能门名称。这些门按墙体处理，门后区域不可达；供消息与前端提示使用。
    closed_doors: list[str] = Field(default_factory=list)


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
    unreachable_cells: int = 0
    scope: RobotScope | None = None
    # 规划时关着的智能门名称；收尾消息据此点名门，而不是泛泛的「家具或墙体」。
    closed_doors: list[str] = Field(default_factory=list)
    # 栅格边长（算面积用）、当前任务的开始时刻与按当前推进方式估算的剩余秒数；待机时后两者为空。
    cell_cm: int = DEFAULT_CELL_CM
    started_at: str | None = None
    eta_seconds: float | None = None
    path: list[GridPoint] = Field(default_factory=list)
    trail: list[TrailPoint] = Field(default_factory=list)
    message: str = ""
    version: int = 0
    updated_at: str = ""
    # 以下字段只随快照落库，供续扫、重规划和重启恢复使用，不进 REST 与 WebSocket。
    marks: list[bool] = Field(default_factory=list, exclude=True)
    resume_path: list[GridPoint] = Field(default_factory=list, exclude=True)
    resume_marks: list[bool] = Field(default_factory=list, exclude=True)
    paused_from: str = Field(default="", exclude=True)
    # 任务收尾后的回座：回到充电座充满后要落到的状态与消息（清扫完成 / 部分不可达）；回不去时就地收尾。
    pending_status: str = Field(default="", exclude=True)
    pending_result: str = Field(default="", exclude=True)


class RobotList(RobotModel):
    items: list[RobotState] = Field(default_factory=list)


class PlanPreview(RobotModel):
    scope: RobotScope | None = None


class RobotCommand(RobotModel):
    action: RobotAction
    scope: RobotScope | None = None


class RobotError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details
