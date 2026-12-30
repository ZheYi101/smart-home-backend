import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.domain.devices import CommandRequest, DeviceError, DeviceSnapshot, utc_now
from app.domain.environment import TemperatureCalculation, TemperatureSession
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.policy import adaptive, temperature as policy

TERMINAL = {"succeeded", "failed", "timed_out"}
SUPERSEDED = "手动控制或停止操作已接管，已跳过本次自动温控"


class TemperatureSkip(Exception):
    """环境缺测、读数过期或季节不适用时跳过本次温控动作。"""

    def __init__(self, reason: str, calculation: TemperatureCalculation | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.calculation = calculation


class TemperatureFailure(Exception):
    def __init__(self, reason: str, calculation: TemperatureCalculation | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.calculation = calculation


class TemperatureService:
    def __init__(
        self,
        environment: SQLiteEnvironmentRepository,
        devices: SQLiteDeviceRepository,
        control: DeviceControlService,
        events: EventBus,
        command_timeout: float = 6.0,
    ) -> None:
        self._environment = environment
        self._devices = devices
        self._control = control
        self._events = events
        self._command_timeout = command_timeout
        self._tasks: set[asyncio.Task] = set()
        self._operation_locks: dict[str, asyncio.Lock] = {}
        self._operation_versions: dict[str, int] = {}

    async def start(
        self,
        device: DeviceSnapshot,
        room_id: str,
        run_id: str,
        strategy: dict[str, object] | None,
        scene_current: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        active = self._operation_guard(device.device_id, room_id)

        def is_current() -> bool:
            return (scene_current is None or scene_current()) and active()

        async with self._operation_lock(device.device_id):
            self._require_current(is_current)
            current = self._devices.get(device.device_id)
            if current is None:
                raise TemperatureFailure("温控设备不存在")
            return await self._start(current, room_id, run_id, strategy, is_current)

    async def _start(
        self,
        device: DeviceSnapshot,
        room_id: str,
        run_id: str,
        strategy: dict[str, object] | None,
        is_current: Callable[[], bool],
    ) -> dict[str, object]:
        normalized = policy.normalize_strategy(strategy)
        sample = self._environment.latest_for_room(room_id)
        if sample is None:
            raise TemperatureSkip("房间缺少环境读数，跳过自动温控")
        rules = self._environment.settings(room_id)
        if rules and rules.enabled:
            if self._devices.manual_override(device.device_id, rules.manual_minutes * 60):
                raise TemperatureSkip("手动接管中，跳过自动温控")
            if adaptive.vacant(sample, rules) and not policy.is_stale(sample.observed_at, adaptive.FRESH_MINUTES):
                raise TemperatureSkip("房间无人，按房间规则保持关闭")
        season = sample.season or policy.season_for_month(datetime.now(UTC).month)
        calculation = policy.calculate_target(
            season,
            sample.indoor_temperature,
            sample.outdoor_temperature,
            sample.humidity_percent,
            sample.observed_at,
            normalized,
        )
        if not calculation.controllable:
            raise TemperatureSkip(calculation.reasons[-1], calculation)
        if policy.is_stale(sample.observed_at, int(normalized["freshnessMinutes"])):
            raise TemperatureSkip(
                f"环境读数已过期（超过 {normalized['freshnessMinutes']} 分钟），跳过自动温控",
                calculation,
            )

        assert calculation.mode is not None and calculation.target_c is not None
        assert sample.indoor_temperature is not None
        decision = policy.decide_power(
            calculation.mode,
            calculation.target_c,
            sample.indoor_temperature,
            bool(device.values.get("power")),
        )
        prefix = f"temp-{uuid4().hex[:12]}"
        await self._apply_decision(device, calculation.mode, calculation.target_c, decision, prefix, is_current)
        self._require_current(is_current)

        self._environment.end_session_for_device(device.device_id, "启动新的自动温控会话")
        session = self._environment.create_session(
            device.device_id,
            run_id,
            room_id,
            calculation.mode,
            calculation.target_c,
            calculation.model_dump(by_alias=True),
        )
        if session is None:
            raise TemperatureSkip("设备所属房间已经改变，请重新启动温控")
        updated = self._environment.update_session_decision(
            session.id, decision.model_dump(by_alias=True),
        )
        if updated is None:
            raise TemperatureSkip(SUPERSEDED)
        self._publish_session(updated, "active")
        return {
            "sessionId": session.id,
            "targetC": session.target_c,
            "mode": session.mode,
            "calculation": calculation.model_dump(by_alias=True),
            "decision": decision.model_dump(by_alias=True),
        }

    async def recheck_room(self, room_id: str) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        for session in self._environment.active_sessions(room_id):
            async with self._operation_lock(session.device_id):
                current = self._environment.active_session_for_device(session.device_id)
                if current is None or current.id != session.id:
                    continue
                try:
                    result = await self._recheck_session(current)
                except TemperatureSkip:
                    continue
                if result is not None:
                    results.append(result)
        return results

    async def _recheck_session(self, session: TemperatureSession) -> dict[str, object] | None:
        # 重查在取得设备操作锁后读取确认状态和最新读数。
        is_current = self._operation_guard(session.device_id, session.room_id, session.id)
        self._require_current(is_current)
        device = self._devices.get(session.device_id)
        sample = self._environment.latest_for_room(session.room_id)
        strategy = session.calculation.get("strategy")
        normalized = policy.normalize_strategy(
            strategy if isinstance(strategy, dict) else None
        )
        current_power = bool(device.values.get("power")) if device is not None else False
        if (
            device is None
            or sample is None
            or sample.indoor_temperature is None
            or policy.is_stale(sample.observed_at, int(normalized["freshnessMinutes"]))
        ):
            payload = {
                "action": "keep",
                "desiredPower": current_power,
                "currentPower": current_power,
                "indoorTemperature": sample.indoor_temperature if sample is not None else None,
                "targetC": session.target_c,
                "mode": session.mode,
                "reason": "环境读数缺失、过期或设备不存在，保持当前开关状态",
                "at": utc_now(),
            }
        else:
            decision = policy.decide_power(
                session.mode, session.target_c, sample.indoor_temperature, current_power,
            )
            payload = decision.model_dump(by_alias=True)
            if decision.action != "keep":
                try:
                    await self._apply_decision(
                        device,
                        session.mode,
                        session.target_c,
                        decision,
                        f"sess-{session.id[:8]}-{uuid4().hex[:6]}",
                        is_current,
                    )
                except TemperatureFailure as error:
                    payload["action"] = "keep"
                    payload["desiredPower"] = current_power
                    payload["reason"] = f"{decision.reason}；执行失败：{error.reason}"
        self._require_current(is_current)
        updated = self._environment.update_session_decision(session.id, payload)
        if updated is None:
            return None
        self._publish_session(updated, "active")
        return payload

    def schedule_recheck(self, room_id: str) -> None:
        task = asyncio.create_task(self.recheck_room(room_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def shutdown(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def sessions(self, room_id: str | None = None) -> list[TemperatureSession]:
        return self._environment.active_sessions(room_id)

    def end_for_vacancy(self, room_id: str) -> None:
        # 也要使正在启动、尚未写入会话表的温控命令失效。
        for device in self._devices.list(room_id=room_id):
            if device.type_id == "builtin.air_conditioner":
                self._end(device.device_id, "房间无人，结束自动温控会话")

    def end_for_manual(self, device_id: str) -> bool:
        return self._end(device_id, "手动接管，结束自动温控会话")

    def _end(self, device_id: str, reason: str) -> bool:
        self._invalidate_operations(device_id)
        session = self._environment.active_session_for_device(device_id)
        if session is None:
            return False
        self._environment.end_session_for_device(device_id, reason)
        ended = session.model_copy(update={"ended_at": utc_now()})
        self._publish_session(ended, "ended", reason)
        return True

    async def stop(
        self, device_id: str, parameters: dict[str, object], scene_current: Callable[[], bool] | None = None,
    ) -> dict[str, object]:
        self._invalidate_operations(device_id)
        power_off = parameters.get("powerOff", True) is not False
        reason = parameters.get("reason")
        end_reason = str(reason) if reason else "场景结束温控会话"
        session = self._environment.active_session_for_device(device_id)
        ended = False
        if session is not None:
            self._environment.end_session_for_device(device_id, end_reason)
            self._publish_session(
                session.model_copy(update={"ended_at": utc_now()}), "ended", end_reason,
            )
            ended = True

        device = self._devices.get(device_id)
        if device is None:
            raise TemperatureFailure("温控设备不存在")
        powered_off = False
        if power_off and bool(device.values.get("power")):
            await self._submit(device, "power", False, f"stop-{uuid4().hex[:12]}", scene_current)
            powered_off = True
        return {
            "sessionEnded": ended,
            "poweredOff": powered_off,
            "reason": end_reason,
        }

    async def _ensure_mode_target(
        self,
        device: DeviceSnapshot,
        mode: str,
        target: float,
        prefix: str,
        is_current: Callable[[], bool],
    ) -> None:
        if device.values.get("mode") != mode:
            await self._submit(device, "mode", mode, f"{prefix}-mode", is_current)
        if device.values.get("targetTemperature") != target:
            await self._submit(device, "targetTemperature", target, f"{prefix}-target", is_current)

    async def _apply_decision(
        self,
        device: DeviceSnapshot,
        mode: str,
        target: float,
        decision,
        prefix: str,
        is_current: Callable[[], bool],
    ) -> None:
        # 会话期望开启时，先确保空调采用本次会话计算出的模式和目标温度。
        if decision.desired_power:
            await self._ensure_mode_target(device, mode, target, prefix, is_current)
        if decision.action == "keep":
            return
        if decision.action == "turn_on":
            await self._submit(device, "power", True, f"{prefix}-power", is_current)
            return
        await self._submit(device, "power", False, f"{prefix}-power", is_current)

    async def _submit(
        self,
        device: DeviceSnapshot,
        capability: str,
        value: object,
        request_id: str,
        is_current: Callable[[], bool] | None = None,
    ) -> None:
        self._require_current(is_current)
        try:
            result = await self._control.submit(
                device.device_id,
                CommandRequest(request_id=request_id, capability=capability, value=value),
                source="temperature",
                is_current=is_current,
            )
        except DeviceError as error:
            raise TemperatureFailure(str(error)) from error
        record = await self._wait_command(device.device_id, result.command.request_id)
        self._require_current(is_current)
        if record is None:
            raise TemperatureFailure("温控命令未找到执行记录")
        if record.status != "succeeded":
            reason = record.reason or {
                "failed": "执行失败", "timed_out": "确认超时", "pending": "等待确认",
                "running": "执行中",
            }.get(record.status, record.status)
            raise TemperatureFailure(f"{capability} 命令{reason}")

    async def _wait_command(self, device_id: str, request_id: str):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._command_timeout
        record = None
        while True:
            record = self._devices.command(device_id, request_id)
            if record is not None and record.status in TERMINAL:
                return record
            if loop.time() >= deadline:
                return record
            await asyncio.sleep(0.1)

    def _operation_lock(self, device_id: str) -> asyncio.Lock:
        return self._operation_locks.setdefault(device_id, asyncio.Lock())

    def _operation_guard(
        self, device_id: str, room_id: str, session_id: str | None = None,
    ) -> Callable[[], bool]:
        version = self._operation_versions.get(device_id, 0)

        def current() -> bool:
            if self._operation_versions.get(device_id, 0) != version:
                return False
            device = self._devices.get(device_id)
            if device is None or device.room_id != room_id:
                return False
            if session_id is None:
                return True
            active = self._environment.active_session_for_device(device_id)
            return active is not None and active.id == session_id

        return current

    def _invalidate_operations(self, device_id: str) -> None:
        self._operation_versions[device_id] = self._operation_versions.get(device_id, 0) + 1

    @staticmethod
    def _require_current(is_current: Callable[[], bool] | None) -> None:
        if is_current is not None and not is_current():
            raise TemperatureSkip(SUPERSEDED)

    def _publish_session(
        self,
        session: TemperatureSession,
        status: str,
        reason: str | None = None,
    ) -> None:
        data = session.model_dump(by_alias=True)
        data["status"] = status
        if reason is not None:
            data["reason"] = reason
        self._events.publish("temperature.session", data)
