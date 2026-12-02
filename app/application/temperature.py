import asyncio
from datetime import UTC, datetime
from uuid import uuid4

from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.domain.devices import CommandRequest, DeviceError, DeviceSnapshot, utc_now
from app.domain.environment import TemperatureCalculation, TemperatureSession
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.policy import temperature as policy

TERMINAL = {"succeeded", "failed", "timed_out"}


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

    async def start(
        self,
        device: DeviceSnapshot,
        room_id: str,
        run_id: str,
        strategy: dict[str, object] | None,
    ) -> dict[str, object]:
        normalized = policy.normalize_strategy(strategy)
        sample = self._environment.latest_for_room(room_id)
        if sample is None:
            raise TemperatureSkip("房间缺少环境读数，跳过自动温控")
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
        if decision.desired_power:
            await self._ensure_mode_target(
                device, calculation.mode, calculation.target_c, prefix,
            )
        await self._apply_decision(device, calculation.mode, calculation.target_c, decision, prefix)

        self._environment.end_session_for_device(device.device_id, "启动新的自动温控会话")
        session = self._environment.create_session(
            device.device_id,
            run_id,
            room_id,
            calculation.mode,
            calculation.target_c,
            calculation.model_dump(by_alias=True),
        )
        self._environment.update_session_decision(
            session.id, decision.model_dump(by_alias=True),
        )
        session = self._environment.active_session_for_device(device.device_id) or session
        self._publish_session(session, "active")
        return {
            "sessionId": session.id,
            "targetC": session.target_c,
            "mode": session.mode,
            "calculation": calculation.model_dump(by_alias=True),
            "decision": decision.model_dump(by_alias=True),
        }

    async def recheck_room(self, room_id: str) -> list[dict[str, object]]:
        sessions = self._environment.active_sessions(room_id)
        if not sessions:
            return []
        sample = self._environment.latest_for_room(room_id)
        results: list[dict[str, object]] = []
        for session in sessions:
            device = self._devices.get(session.device_id)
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
                decision = {
                    "action": "keep",
                    "desiredPower": current_power,
                    "currentPower": current_power,
                    "indoorTemperature": (
                        sample.indoor_temperature if sample is not None else None
                    ),
                    "targetC": session.target_c,
                    "mode": session.mode,
                    "reason": "环境读数缺失、过期或设备不存在，保持当前开关状态",
                    "at": utc_now(),
                }
                self._environment.update_session_decision(session.id, decision)
                self._publish_session(self._session_after_update(session), "active")
                results.append(decision)
                continue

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
                    )
                except TemperatureFailure as error:
                    payload["action"] = "keep"
                    payload["desiredPower"] = current_power
                    payload["reason"] = f"{decision.reason}；执行失败：{error.reason}"
            self._environment.update_session_decision(session.id, payload)
            self._publish_session(self._session_after_update(session), "active")
            results.append(payload)
        return results

    def schedule_recheck(self, room_id: str) -> None:
        task = asyncio.create_task(self.recheck_room(room_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def sessions(self, room_id: str | None = None) -> list[TemperatureSession]:
        return self._environment.active_sessions(room_id)

    def end_for_manual(self, device_id: str) -> bool:
        session = self._environment.active_session_for_device(device_id)
        if session is None:
            return False
        self._environment.end_session_for_device(device_id, "手动接管，结束自动温控会话")
        ended = session.model_copy(update={"ended_at": utc_now()})
        self._publish_session(ended, "ended", "手动接管，结束自动温控会话")
        return True

    async def stop(self, device_id: str, parameters: dict[str, object]) -> dict[str, object]:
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
            await self._submit(device, "power", False, f"stop-{uuid4().hex[:12]}")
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
    ) -> None:
        if device.values.get("mode") != mode:
            await self._submit(device, "mode", mode, f"{prefix}-mode")
        if device.values.get("targetTemperature") != target:
            await self._submit(device, "targetTemperature", target, f"{prefix}-target")

    async def _apply_decision(
        self,
        device: DeviceSnapshot,
        mode: str,
        target: float,
        decision,
        prefix: str,
    ) -> None:
        if decision.action == "keep":
            return
        if decision.action == "turn_on":
            await self._submit(device, "power", True, f"{prefix}-power")
            return
        await self._submit(device, "power", False, f"{prefix}-power")

    async def _submit(self, device: DeviceSnapshot, capability: str, value: object,
                      request_id: str) -> None:
        try:
            result = await self._control.submit(
                device.device_id,
                CommandRequest(request_id=request_id, capability=capability, value=value),
                source="temperature",
            )
        except DeviceError as error:
            raise TemperatureFailure(str(error)) from error
        record = await self._wait_command(device.device_id, result.command.request_id)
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

    def _session_after_update(self, session: TemperatureSession) -> TemperatureSession:
        updated = self._environment.active_session_for_device(session.device_id)
        return updated or session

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
