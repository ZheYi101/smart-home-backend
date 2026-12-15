"""识图只生成候选，不接受来自模型的业务主键、动作或设备配置。"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints


class VisionError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        super().__init__(message)
        self.code = code
        self.status = status


class VisionProvider(BaseModel):
    name: str
    baseUrl: str
    model: str
    requiresKey: bool = True


class VisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    mode: Literal["floorplan", "photo"]
    engine: Literal["api", "local"] = "api"
    baseUrl: str = Field(default="", max_length=300)
    model: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_./:+-]{0,119}$")
    apiKey: SecretStr = Field(default=SecretStr(""), max_length=512, repr=False)
    image: str = Field(min_length=16, max_length=3_500_000, repr=False)


Coordinate = Annotated[float, Field(ge=0, le=1000, allow_inf_nan=False, strict=True)]
Pair = tuple[Coordinate, Coordinate]
Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False, strict=True)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48,
                                       pattern=r"^[^\x00-\x1f<>]+$")]


class SeenItem(BaseModel):
    name: Label
    kind: Literal["sofa", "bed", "table", "lamp", "ac", "curtain", "chair", "tv", "plant",
                  "coffee-table", "fridge", "toilet", "other"] = "other"
    center: Pair = (500, 500)
    rotation: Literal[0, 90, 180, 270] = 0
    confidence: Probability = .5


class SeenRoom(BaseModel):
    name: Label
    roomType: Literal["living", "bedroom", "kitchen", "bathroom", "study", "balcony", "hall", "other"]
    outline: list[Pair] = Field(min_length=3, max_length=32)
    confidence: Probability = .5
    furniture: list[SeenItem] = Field(default_factory=list, max_length=32)


class VisionResult(BaseModel):
    rooms: list[SeenRoom] = Field(max_length=32)
    skipped: int = 0
