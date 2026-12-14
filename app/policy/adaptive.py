"""只对明确选择联动的单次模拟样本执行规则。"""
from app.domain.devices import DeviceSnapshot
from app.domain.environment import EnvironmentSample

MANUAL_SECONDS = 600
LIGHT_THRESHOLD = 150
HUMIDITY_THRESHOLD = 70
ELIGIBLE = {"builtin.light", "builtin.air_conditioner"}


def decide(
    sample: EnvironmentSample, device: DeviceSnapshot,
) -> tuple[str, list[tuple[str, object]]]:
    if sample.occupied is None:
        return "未提供人体存在读数，保持原状态", []
    if not sample.occupied:
        return "房间无人，关闭电源", [("power", False)]
    if device.type_id == "builtin.light":
        if sample.illuminance_lux is not None and sample.illuminance_lux < LIGHT_THRESHOLD:
            return "房间有人且光照低于 150 lx，开灯", [("power", True)]
        return "未达到低照度条件，保持原状态", []
    if sample.humidity_percent is not None and sample.humidity_percent >= HUMIDITY_THRESHOLD:
        return "房间有人且湿度达到 70%，开启除湿", [("mode", "dry"), ("power", True)]
    return "未达到高湿条件，保持原状态", []
