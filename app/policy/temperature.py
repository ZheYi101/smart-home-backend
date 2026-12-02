from datetime import UTC, datetime

from app.domain.environment import (
    Season,
    TemperatureCalculation,
    TemperatureDecision,
    TemperatureMode,
)
from app.domain.devices import utc_now

COOL_MIN, COOL_MAX = 24.0, 28.0
HEAT_MIN, HEAT_MAX = 18.0, 22.0
STRATEGY_DEFAULTS = {
    "coolTargetC": 26.0,
    "heatTargetC": 20.0,
    "freshnessMinutes": 30,
}


def season_for_month(month: int) -> Season:
    if month in (6, 7, 8):
        return "summer"
    if month in (12, 1, 2):
        return "winter"
    return "transition"


def normalize_strategy(raw: dict[str, object] | None) -> dict[str, object]:
    """校验并补齐温控策略参数，非法值直接拒绝保存或运行。"""
    source = raw or {}
    strategy: dict[str, object] = dict(STRATEGY_DEFAULTS)
    for key in STRATEGY_DEFAULTS:
        if key in source:
            strategy[key] = source[key]

    cool_target = _number(strategy["coolTargetC"], "夏季目标温度")
    heat_target = _number(strategy["heatTargetC"], "冬季目标温度")
    if not COOL_MIN <= cool_target <= COOL_MAX:
        raise ValueError(f"夏季目标温度必须在 {COOL_MIN:.0f}～{COOL_MAX:.0f}°C")
    if not HEAT_MIN <= heat_target <= HEAT_MAX:
        raise ValueError(f"冬季目标温度必须在 {HEAT_MIN:.0f}～{HEAT_MAX:.0f}°C")
    freshness = strategy["freshnessMinutes"]
    if isinstance(freshness, bool) or not isinstance(freshness, (int, float)):
        raise ValueError("环境读数有效期必须是数字")
    if not 1 <= freshness <= 1440:
        raise ValueError("环境读数有效期必须在 1～1440 分钟")
    return {
        "coolTargetC": cool_target,
        "heatTargetC": heat_target,
        "freshnessMinutes": int(freshness),
    }


def age_seconds(observed_at: str, now: datetime | None = None) -> int:
    moment = now or datetime.now(UTC)
    parsed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    return max(0, int((moment - parsed).total_seconds()))


def is_stale(observed_at: str | None, freshness_minutes: int,
             now: datetime | None = None) -> bool:
    if observed_at is None:
        return True
    return age_seconds(observed_at, now) > freshness_minutes * 60


def calculate_target(
    season: Season,
    indoor: float | None,
    outdoor: float | None,
    humidity: float | None,
    observed_at: str | None,
    strategy: dict[str, object] | None = None,
) -> TemperatureCalculation:
    """按季节、室内外温度和湿度计算目标温度，并记录每项依据。"""
    normalized = normalize_strategy(strategy)
    reasons: list[str] = []
    if season == "transition":
        return TemperatureCalculation(
            season=season,
            strategy=normalized,
            indoor_temperature=indoor,
            outdoor_temperature=outdoor,
            humidity_percent=humidity,
            observed_at=observed_at,
            reasons=["过渡季优先建议自然通风，本次不启动自动温控"],
            controllable=False,
        )

    missing = [
        label for label, value in (
            ("室内温度", indoor), ("室外温度", outdoor), ("湿度", humidity),
        ) if value is None
    ]
    if missing:
        return TemperatureCalculation(
            season=season,
            strategy=normalized,
            indoor_temperature=indoor,
            outdoor_temperature=outdoor,
            humidity_percent=humidity,
            observed_at=observed_at,
            reasons=[f"缺少{'、'.join(missing)}读数，跳过自动温控"],
            controllable=False,
        )

    assert indoor is not None and outdoor is not None and humidity is not None
    mode: TemperatureMode = "cool" if season == "summer" else "heat"
    if mode == "cool":
        target = float(normalized["coolTargetC"])
        reasons.append(f"夏季目标温度基线 {target:.0f}°C，约束区间 24～28°C")
        if humidity > 70:
            target -= 1
            reasons.append(f"湿度 {humidity:.0f}% 偏高，目标温度下调 1°C 加强降温除湿")
        if indoor >= 29:
            target -= 1
            reasons.append(f"室内 {indoor:.1f}°C 明显偏高，目标温度下调 1°C")
        if outdoor >= 35:
            target += 1
            reasons.append(f"室外 {outdoor:.1f}°C 高温，目标温度上调 1°C 控制能耗")
        target = min(COOL_MAX, max(COOL_MIN, target))
    else:
        target = float(normalized["heatTargetC"])
        reasons.append(f"冬季目标温度基线 {target:.0f}°C，约束区间 18～22°C")
        if indoor <= 17:
            target += 1
            reasons.append(f"室内 {indoor:.1f}°C 明显偏低，目标温度上调 1°C 加强制热")
        if outdoor <= 0:
            target -= 1
            reasons.append(f"室外 {outdoor:.1f}°C 严寒，目标温度下调 1°C 控制能耗")
        target = min(HEAT_MAX, max(HEAT_MIN, target))

    reasons.append(
        f"采用室内 {indoor:.1f}°C、室外 {outdoor:.1f}°C、湿度 {humidity:.0f}% 作为本次依据"
    )
    return TemperatureCalculation(
        season=season,
        mode=mode,
        target_c=target,
        indoor_temperature=indoor,
        outdoor_temperature=outdoor,
        humidity_percent=humidity,
        observed_at=observed_at,
        strategy=normalized,
        reasons=reasons,
        controllable=True,
    )


def decide_power(
    mode: TemperatureMode,
    target: float,
    indoor: float,
    current_power: bool,
) -> TemperatureDecision:
    """按 1°C 滞回决定开关；仅在确认开关需要变化时返回开或关。"""
    if mode == "cool":
        if indoor >= target + 1:
            desired = True
            action = "keep" if current_power else "turn_on"
            reason = (
                f"室温 {indoor:.1f}°C ≥ 目标 {target:.0f}+1°C，"
                f"{'制冷已开启，保持' if current_power else '开启制冷'}"
            )
        elif indoor <= target:
            desired = False
            action = "keep" if not current_power else "turn_off"
            reason = (
                f"室温 {indoor:.1f}°C ≤ 目标 {target:.0f}°C，"
                f"{'制冷已关闭，保持' if not current_power else '关闭制冷'}"
            )
        else:
            desired, action = current_power, "keep"
            reason = (
                f"室温 {indoor:.1f}°C 处于目标 {target:.0f}°C 与 {target + 1:.0f}°C "
                f"的 1°C 滞回区间，保持当前状态"
            )
    else:
        if indoor <= target - 1:
            desired = True
            action = "keep" if current_power else "turn_on"
            reason = (
                f"室温 {indoor:.1f}°C ≤ 目标 {target:.0f}−1°C，"
                f"{'制热已开启，保持' if current_power else '开启制热'}"
            )
        elif indoor >= target:
            desired = False
            action = "keep" if not current_power else "turn_off"
            reason = (
                f"室温 {indoor:.1f}°C ≥ 目标 {target:.0f}°C，"
                f"{'制热已关闭，保持' if not current_power else '关闭制热'}"
            )
        else:
            desired, action = current_power, "keep"
            reason = (
                f"室温 {indoor:.1f}°C 处于目标 {target:.0f}°C 与 {target - 1:.0f}°C "
                f"的 1°C 滞回区间，保持当前状态"
            )
    return TemperatureDecision(
        action=action,
        desired_power=desired,
        current_power=current_power,
        indoor_temperature=indoor,
        target_c=target,
        mode=mode,
        reason=reason,
        at=utc_now(),
    )


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须是数字")
    return float(value)
