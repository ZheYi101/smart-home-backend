from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

Season = Literal["summer", "winter", "transition"]
TemperatureMode = Literal["cool", "heat"]


class EnvironmentModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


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
    sample_id: int | None = None
    illuminance_lux: float | None = None
    occupied: bool | None = None
    decisions: list[str] = Field(default_factory=list)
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
