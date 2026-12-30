from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

Season = Literal["summer", "winter", "transition"]
TemperatureMode = Literal["cool", "heat"]
AutomationTrigger = Literal["reading", "once", "settings", "resume", "expired"]


class EnvironmentModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class RoomAutomation(EnvironmentModel):
    """按房间保存。旧房间默认不自动控制任何设备。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(default=0, ge=0)
    enabled: bool = False
    lighting: bool = True
    drying: bool = True
    vacant_off: bool = True
    light_below_lux: int = Field(default=150, ge=1, le=5000)
    dry_at_percent: int = Field(default=70, ge=40, le=95)
    manual_minutes: int = Field(default=10, ge=1, le=120)

    @model_validator(mode="after")
    def check_enabled(self) -> "RoomAutomation":
        if self.enabled and not (self.lighting or self.drying or self.vacant_off):
            raise ValueError("开启自动联动时请至少选择一项规则")
        return self


class ManualHold(EnvironmentModel):
    device_id: str
    device_name: str
    version: int
    until: str


class ResumeAutomation(EnvironmentModel):
    version: int = Field(ge=1, strict=True)


class AdaptiveDecision(EnvironmentModel):
    device_id: str | None = None
    device_name: str = ""
    outcome: Literal["applied", "kept", "skipped", "manual", "temperature", "failed", "cancelled"]
    reason: str

    def summary(self) -> str:
        return f"{self.device_name} · {self.reason}" if self.device_name else self.reason


class AutomationRun(EnvironmentModel):
    at: str
    trigger: AutomationTrigger
    settings: RoomAutomation
    results: list[AdaptiveDecision]


class EnvironmentSample(EnvironmentModel):
    sample_id: int | None = None
    illuminance_lux: float | None = None
    occupied: bool | None = None
    room_id: str
    observed_at: str
    indoor_temperature: float | None = None
    outdoor_temperature: float | None = None
    humidity_percent: float | None = None
    season: Season | None = None
    source: str


class EnvironmentReading(EnvironmentModel):
    as_of: str
    sample_id: int | None = None
    illuminance_lux: float | None = None
    occupied: bool | None = None
    decisions: list[str] = Field(default_factory=list)
    automation: RoomAutomation = Field(default_factory=RoomAutomation)
    holds: list[ManualHold] = Field(default_factory=list)
    last_run: AutomationRun | None = None
    room_id: str
    room_name: str
    indoor_temperature: float | None = None
    outdoor_temperature: float | None = None
    humidity_percent: float | None = None
    season: Season | None = None
    observed_at: str | None = None
    source: str | None = None
    stale: bool = True
    age_seconds: int | None = None


class EnvironmentList(EnvironmentModel):
    items: list[EnvironmentReading]


class EnvironmentHistoryEntry(EnvironmentSample):
    runs: list[AutomationRun] = Field(default_factory=list)


class EnvironmentHistory(EnvironmentModel):
    items: list[EnvironmentHistoryEntry]


class InjectEnvironment(EnvironmentModel):
    illuminance_lux: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    occupied: bool | None = Field(default=None, strict=True)
    adaptive: bool = Field(default=False, strict=True)
    room_id: str
    indoor_temperature: float = Field(ge=-20, le=60)
    outdoor_temperature: float = Field(ge=-40, le=60)
    humidity_percent: float = Field(ge=0, le=100)
    season: Season | None = None


class TemperatureCalculation(EnvironmentModel):
    season: Season
    mode: TemperatureMode | None = None
    target_c: float | None = None
    indoor_temperature: float | None = None
    outdoor_temperature: float | None = None
    humidity_percent: float | None = None
    observed_at: str | None = None
    strategy: dict[str, object] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)
    controllable: bool = False


class TemperatureDecision(EnvironmentModel):
    action: Literal["turn_on", "turn_off", "keep"]
    desired_power: bool
    current_power: bool
    indoor_temperature: float
    target_c: float
    mode: TemperatureMode
    reason: str
    at: str


class TemperatureSession(EnvironmentModel):
    id: str
    device_id: str
    device_name: str
    room_id: str
    room_name: str
    run_id: str
    mode: TemperatureMode
    target_c: float
    calculation: dict[str, object]
    started_at: str
    ended_at: str | None = None
    last_decision: dict[str, object] | None = None


class TemperatureSessionList(EnvironmentModel):
    items: list[TemperatureSession]
