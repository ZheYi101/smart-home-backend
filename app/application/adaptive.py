import asyncio
from uuid import uuid4

from app.control.service import DeviceControlService
from app.domain.devices import CommandRequest, DeviceError, DeviceSnapshot, utc_now
from app.domain.environment import (
    AdaptiveDecision, AutomationRun, AutomationTrigger, EnvironmentSample, RoomAutomation,
)
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.policy import adaptive
from app.policy.temperature import is_stale


class AdaptiveScene:
    """按房间决策，逐台确认。同一设备上的重算等上一轮结束后再读状态。"""

    def __init__(
        self,
        environment: SQLiteEnvironmentRepository,
        devices: SQLiteDeviceRepository,
        control: DeviceControlService,
    ) -> None:
        self._environment = environment
        self._devices = devices
        self._control = control
        self._locks: dict[str, asyncio.Lock] = {}

    async def run(self, sample: EnvironmentSample, actor_id: str | None) -> list[str]:
        settings = self._environment.settings(sample.room_id) or RoomAutomation()
        run = await self.evaluate(sample, actor_id, settings, "once")
        return [result.summary() for result in run.results]

    async def evaluate(
        self, sample: EnvironmentSample, actor_id: str | None, settings: RoomAutomation,
        trigger: AutomationTrigger, only_device: str | None = None,
    ) -> AutomationRun:
        devices = [
            device for device in self._devices.list(room_id=sample.room_id)
            if device.type_id in adaptive.ELIGIBLE and (only_device is None or device.device_id == only_device)
        ]
        with self._devices.batch():
            decisions = await asyncio.gather(*(
                self._apply(sample, device, actor_id, settings) for device in devices
            ))
        if not decisions:
            decisions = [AdaptiveDecision(outcome="skipped", reason="房间内没有可联动的灯或空调")]
        run = AutomationRun(at=utc_now(), trigger=trigger, settings=settings, results=decisions)
        if sample.sample_id is not None:
            self._environment.record_run(sample.room_id, sample.sample_id, run)
        return run

    def _blocked(
        self, sample: EnvironmentSample, device: DeviceSnapshot, settings: RoomAutomation,
    ) -> AdaptiveDecision | None:
        device_id = device.device_id

        def stop(outcome: str, reason: str) -> AdaptiveDecision:
            return AdaptiveDecision(device_id=device_id, device_name=device.name, outcome=outcome, reason=reason)

        latest = self._environment.latest_for_room(sample.room_id)
        if not latest or latest.sample_id != sample.sample_id:
            return stop("cancelled", "已收到更新的读数，停止旧联动")
        if is_stale(sample.observed_at, adaptive.FRESH_MINUTES):
            return stop("skipped", "读数已超过 30 分钟，等待新读数")
        if self._environment.settings(sample.room_id) != settings:
            return stop("cancelled", "房间规则已变更，停止旧联动")
        current = self._devices.get(device_id)
        if not current or current.room_id != sample.room_id:
            return stop("cancelled", "设备已移出房间")
        if not current.online:
            return stop("skipped", "设备离线，跳过联动")
        if self._devices.manual_override(device_id, settings.manual_minutes * 60):
            return stop("manual", f"手动操作优先，确认后 {settings.manual_minutes} 分钟内不联动")
        if self._environment.active_session_for_device(device_id):
            return stop("temperature", "自动温控会话优先，暂不切换到除湿")
        return None

    async def _apply(
        self, sample: EnvironmentSample, device: DeviceSnapshot, actor_id: str | None, settings: RoomAutomation,
    ) -> AdaptiveDecision:
        async with self._locks.setdefault(device.device_id, asyncio.Lock()):
            blocked = self._blocked(sample, device, settings)
            if blocked:
                return blocked
            latest = self._devices.get(device.device_id)
            if not latest:
                return AdaptiveDecision(device_id=device.device_id, device_name=device.name,
                                        outcome="cancelled", reason="设备已移除")
            return await self._execute(sample, latest, actor_id, settings)

    async def _execute(
        self, sample: EnvironmentSample, device: DeviceSnapshot, actor_id: str | None, settings: RoomAutomation,
    ) -> AdaptiveDecision:
        device_id = device.device_id
        managed = self._devices.last_control_room(device_id) == sample.room_id
        reason, actions = adaptive.decide(sample, device, settings, managed=managed)

        def result(outcome: str, message: str) -> AdaptiveDecision:
            return AdaptiveDecision(device_id=device_id, device_name=device.name, outcome=outcome, reason=message)

        def current() -> bool:
            return self._blocked(sample, device, settings) is None

        executed = False
        for capability, value in actions:
            blocked = self._blocked(sample, device, settings)
            if blocked:
                return blocked
            latest = self._devices.get(device_id)
            if not latest:
                return result("cancelled", "设备已移除")
            if latest.values.get(capability) == value:
                continue
            request_id = f"env-{sample.sample_id}-{uuid4().hex}"
            try:
                await self._control.submit(
                    device_id, CommandRequest(request_id=request_id, capability=capability, value=value),
                    source="scene", actor_id=actor_id, is_current=current,
                    environment_sample_id=sample.sample_id,
                )
            except DeviceError as error:
                return result("failed", f"{reason}，下发失败 · {error}")
            # 得到上一条确认才执行下一步，避免切换模式失败后误开机。
            for _ in range(100):
                record = self._devices.command(device_id, request_id)
                if record and record.status == "succeeded":
                    executed = True
                    break
                if record and record.status in ("failed", "timed_out"):
                    return self._blocked(sample, device, settings) or result(
                        "failed", f"{reason}，未完成 · {record.reason}",
                    )
                await asyncio.sleep(0.05)
            else:
                return result("failed", f"{reason}，等待确认超时，后续步骤暂停")
        if executed:
            return result("applied", reason + "，已确认")
        return result("kept", reason + ("，已是目标状态" if actions else ""))
