from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pydantic.alias_generators import to_camel

SceneKind = Literal["home", "away", "sleep", "custom"]
SceneName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
SceneActionType = Literal["device_command", "dynamic_temperature", "stop_temperature", "robot_command"]
SceneRunStatus = Literal["pending", "running", "succeeded", "partial", "failed", "skipped"]
SceneStepStatus = Literal["pending", "running", "succeeded", "failed", "timed_out", "skipped"]


class SceneModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class SceneConditions(SceneModel):
    require_confirmed_empty: bool = False
    require_any_device_online: bool = True


class SceneAction(SceneModel):
    position: int
    action_type: SceneActionType
    device_id: str
    device_name: str | None = None
    room_id: str | None = None
    capability: str | None = None
    value: object | None = None
    delay_ms: int = 0
    parameters: dict[str, object] = Field(default_factory=dict)


class Scene(SceneModel):
    id: str
    kind: SceneKind
    name: str
    enabled: bool
    conditions: SceneConditions
    actions: list[SceneAction]
    updated_at: str
    use_default_actions: bool = Field(default=False, exclude=True, repr=False)


class SceneList(SceneModel):
    items: list[Scene]


class SceneActionInput(SceneModel):
    action_type: SceneActionType
    device_id: str
    capability: str | None = None
    value: object | None = None
    delay_ms: int = Field(default=0, ge=0, le=600000)
    parameters: dict[str, object] = Field(default_factory=dict)


class SceneConfiguration(SceneModel):
    enabled: bool
    conditions: SceneConditions = Field(default_factory=SceneConditions)
    actions: list[SceneActionInput] = Field(default_factory=list, max_length=20)


class CreateScene(SceneConfiguration):
    name: SceneName


class SaveScene(SceneConfiguration):
    name: SceneName | None = None


class RunScene(SceneModel):
    request_id: str
    context: dict[str, object] = Field(default_factory=dict)


class SceneRunStep(SceneModel):
    position: int
    status: SceneStepStatus
    action_type: SceneActionType | None = None
    device_id: str | None = None
    device_name: str | None = None
    reason: str | None = None
    details: dict[str, object] = Field(default_factory=dict)
    started_at: str | None = None
    finished_at: str | None = None


class SceneRun(SceneModel):
    actor_id: str = Field(default="system-demo", exclude=True)
    id: str
    scene_id: str
    scene_name: str
    scene_kind: SceneKind
    status: SceneRunStatus
    version: int
    context: dict[str, object]
    reason: str | None = None
    steps: list[SceneRunStep]
    created_at: str
    finished_at: str | None = None


class SceneRunList(SceneModel):
    items: list[SceneRun]


class SceneRunAccepted(SceneModel):
    run_id: str
    scene_id: str
    status: SceneRunStatus


class SceneError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, **details: object) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details
