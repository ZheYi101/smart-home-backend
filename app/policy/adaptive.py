"""房间自动化的纯规则。开灯和除湿分开判断，是否允许下发由用例层在执行前复核。"""
from app.domain.devices import DeviceSnapshot
from app.domain.environment import EnvironmentSample, RoomAutomation

ELIGIBLE = {"builtin.light", "builtin.air_conditioner"}
FRESH_MINUTES = 30
LIGHT_BAND = 50
HUMIDITY_BAND = 5


def vacant(sample: EnvironmentSample, settings: RoomAutomation) -> bool:
    return settings.vacant_off and sample.occupied is False


def decide(
    sample: EnvironmentSample,
    device: DeviceSnapshot,
    settings: RoomAutomation | None = None,
    *,
    managed: bool = False,
) -> tuple[str, list[tuple[str, object]]]:
    rules = settings or RoomAutomation()
    if sample.occupied is None:
        return "未提供人体存在读数，保持原状态", []
    if vacant(sample, rules):
        return "房间无人，优先关闭电源", [("power", False)]
    if not sample.occupied:
        return "房间无人，未开启无人关闭，保持原状态", []
    power = bool(device.values.get("power"))
    if device.type_id == "builtin.light":
        if not rules.lighting:
            return "未开启暗时补光", []
        lux = sample.illuminance_lux
        if lux is None:
            return "缺少光照读数，保持灯光", []
        threshold = rules.light_below_lux
        if lux < threshold:
            actions: list[tuple[str, object]] = []
            # 亮度为零时只打开电源仍然没有光。
            if device.values.get("brightness") == 0:
                actions.append(("brightness", 50))
            actions.append(("power", True))
            return f"房间有人，{lux:g} lx 低于 {threshold} lx，开灯", actions
        if power and managed:
            if lux >= threshold + LIGHT_BAND:
                return f"光照恢复到 {lux:g} lx，关闭自动开启的灯", [("power", False)]
            return f"光照 {lux:g} lx，达到 {threshold + LIGHT_BAND} lx 后再关灯", []
        return f"光照 {lux:g} lx，不低于 {threshold} lx，保持灯光", []
    if device.type_id != "builtin.air_conditioner" or not rules.drying:
        return "未开启高湿除湿", []
    humidity = sample.humidity_percent
    if humidity is None:
        return "缺少湿度读数，保持空调状态", []
    high = rules.dry_at_percent
    if humidity >= high:
        return f"房间有人，湿度 {humidity:g}% 达到 {high}%，开启除湿", [("mode", "dry"), ("power", True)]
    if power and managed and device.values.get("mode") == "dry":
        if humidity <= high - HUMIDITY_BAND:
            return f"湿度回落到 {humidity:g}%，结束自动除湿", [("power", False)]
        return f"湿度 {humidity:g}%，降至 {high - HUMIDITY_BAND}% 后再结束除湿", []
    return f"湿度 {humidity:g}%，未达到 {high}%，保持空调状态", []
