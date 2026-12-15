"""校验模型的有限几何输出并降级保留可用部分。"""
import json
from typing import Protocol

from pydantic import ValidationError
from shapely.geometry import Polygon

from app.domain.vision import SeenItem, SeenRoom, VisionError, VisionInput, VisionResult

RECTANGLE = [[0, 0], [1000, 0], [1000, 1000], [0, 1000]]


class VisionAdapter(Protocol):
    async def recognize(self, data: VisionInput) -> str: ...


class LocalAdapter(VisionAdapter, Protocol):
    @property
    def ready(self) -> bool: ...
    downloading: bool
    progress: int
    async def prepare(self) -> None: ...


class RecognizeLayout:
    def __init__(self, adapter: VisionAdapter, local: LocalAdapter):
        self.adapter = adapter
        self.local = local

    async def execute(self, data: VisionInput) -> VisionResult:
        adapter = self.local if data.engine == "local" else self.adapter
        raw = await adapter.recognize(data)
        return parse_candidates(raw, photo=data.mode == "photo")


def parse_candidates(content: str, *, photo: bool) -> VisionResult:
    # 有些兼容服务会在 JSON 外加 Markdown 围栏。其余自由文本不作为指令执行。
    text = content.strip()
    if text.startswith(("```json\n", "```\n")) and text.endswith("```"):
        text = text.split("\n", 1)[1][:-3].strip()
    try:
        result = json.loads(text)
    except (ValueError, RecursionError):
        result = None
    source = result.get("rooms") if isinstance(result, dict) else None
    if not isinstance(source, list) or len(source) > 32:
        raise VisionError("INVALID_VISION_RESULT", "模型未返回可用的房间列表，请改用支持图片和 JSON 的模型。", 502)

    rooms: list[SeenRoom] = []
    skipped = 0
    remaining = 96
    for candidate in source:
        if not isinstance(candidate, dict) or (photo and rooms):
            skipped += 1
            continue
        objects = candidate.get("furniture", [])
        if not isinstance(objects, list):
            objects = []
            skipped += 1
        try:
            room = SeenRoom.model_validate({
                **candidate, "furniture": [],
                "outline": RECTANGLE if photo else candidate.get("outline"),
            })
            if room.outline[0] == room.outline[-1]:
                room.outline.pop()
            if len(set(room.outline)) != len(room.outline) or len(room.outline) < 3:
                raise ValueError
            shape = Polygon(room.outline)
            if not shape.is_valid or shape.area < 100:
                raise ValueError
        except ValueError:
            skipped += 1
            continue
        limit = min(32, remaining)
        skipped += max(0, len(objects) - limit)
        for obj in objects[:limit]:
            try:
                room.furniture.append(SeenItem.model_validate(obj))
                remaining -= 1
            except ValidationError:
                skipped += 1
        rooms.append(room)
    if not rooms:
        raise VisionError("NO_ROOMS", "没有识别到可用房间。请换用清晰图片、检查图片类型，或铺底图手动画。")
    return VisionResult(rooms=rooms, skipped=skipped)
