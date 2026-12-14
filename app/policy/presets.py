from __future__ import annotations

from app.domain.devices import DeviceSnapshot
from app.domain.scenes import SceneAction, SceneActionType, SceneKind


def preset_actions(
    kind: SceneKind, candidates: list[tuple[DeviceSnapshot, str | None]],
) -> list[SceneAction]:
    """只为尚未配置的预设选代表设备，同一用途按户型顺序取第一件。"""
    def pick(type_id: str, room: str | None = None) -> DeviceSnapshot | None:
        return next((
            device for device, room_type in candidates
            if device.type_id == type_id and (room is None or room_type == room)
        ), None)

    hall = pick("builtin.light", "hall")
    living = pick("builtin.light", "living")
    primary = living or hall or pick("builtin.light")
    bedroom = pick("builtin.light", "bedroom") or primary
    ac = pick("builtin.air_conditioner", "living") or pick("builtin.air_conditioner")
    curtain = pick("builtin.curtain", "living") or pick("builtin.curtain")
    actions: list[SceneAction] = []

    def add(
        action_type: SceneActionType,
        device: DeviceSnapshot,
        capability: str | None = None,
        value: object | None = None,
        delay_ms: int = 0,
        parameters: dict[str, object] | None = None,
    ) -> None:
        actions.append(SceneAction(
            position=len(actions),
            action_type=action_type,
            device_id=device.device_id,
            device_name=device.name,
            room_id=device.room_id,
            capability=capability,
            value=value,
            delay_ms=delay_ms,
            parameters=parameters or {},
        ))

    if kind == "home":
        if hall and hall is not primary:
            add("device_command", hall, "power", True)
        if primary:
            add("device_command", primary, "power", True)
            add("device_command", primary, "brightness", 70)
        if ac:
            add("dynamic_temperature", ac)
    elif kind == "away":
        if hall and hall is not primary:
            add("device_command", hall, "power", False)
        if primary:
            add("device_command", primary, "power", False)
        if ac:
            add(
                "stop_temperature", ac,
                parameters={"powerOff": True, "reason": "离家场景结束自动温控"},
            )
        if curtain:
            add("device_command", curtain, "opening", 0, delay_ms=1000)
    elif kind == "sleep":
        for light in (hall, living):
            if light and light is not bedroom:
                add("device_command", light, "power", False)
        if bedroom:
            add("device_command", bedroom, "brightness", 20)
            add("device_command", bedroom, "colorTemperature", 2700)
            add("device_command", bedroom, "power", False, delay_ms=5000)
    return actions
