import asyncio
import logging
from uuid import uuid4

from app.control.service import DeviceControlService
from app.domain.devices import CommandRequest, DeviceError, DeviceSnapshot
from app.domain.environment import EnvironmentSample
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.policy import adaptive


class AdaptiveScene:
    def __init__(
        self,
        environment: SQLiteEnvironmentRepository,
        devices: SQLiteDeviceRepository,
        control: DeviceControlService,
    ) -> None:
        self._environment = environment
        self._devices = devices
        self._control = control

    async def run(self, sample: EnvironmentSample, actor_id: str | None) -> list[str]:
        devices = [
            device for device in self._devices.list(room_id=sample.room_id)
            if device.type_id in adaptive.ELIGIBLE
        ]
        results = await asyncio.gather(*(
            self._apply(sample, device, actor_id) for device in devices
        ))
        lines = [f"{device.name} · {result}" for device, result in zip(devices, results)]
        if not lines:
            lines = ["本房间未布放可联动的灯或空调"]
        logging.getLogger(__name__).info("环境联动 sample=%s decisions=%r", sample.sample_id, lines)
        return lines

    def _blocked(self, sample: EnvironmentSample, device_id: str) -> str | None:
        latest = self._environment.latest_for_room(sample.room_id)
        if not latest or latest.sample_id != sample.sample_id:
            return "已收到更新的读数，停止旧联动"
        current = self._devices.get(device_id)
        if not current or current.room_id != sample.room_id:
            return "设备已移出房间"
        if not current.online:
            return "设备离线，跳过联动"
        if self._devices.manual_override(device_id, adaptive.MANUAL_SECONDS):
            return "手动操作优先，确认后 10 分钟内不联动"
        if self._environment.active_session_for_device(device_id):
            return "自动温控会话优先，保持当前策略"
        return None

    async def _apply(
        self, sample: EnvironmentSample, device: DeviceSnapshot, actor_id: str | None,
    ) -> str:
        device_id = device.device_id
        reason, actions = adaptive.decide(sample, device)
        if not actions:
            return reason
        blocked = self._blocked(sample, device_id)
        if blocked:
            return blocked

        def current() -> bool:
            return self._blocked(sample, device_id) is None

        executed = False
        for capability, value in actions:
            latest = self._devices.get(device_id)
            if not latest or not current():
                return "设备或读数已变化，取消联动"
            if latest.values.get(capability) == value:
                continue
            request_id = f"env-{sample.sample_id}-{uuid4().hex}"
            try:
                await self._control.submit(
                    device_id, CommandRequest(request_id=request_id, capability=capability, value=value),
                    source="scene", actor_id=actor_id, is_current=current,
                )
            except DeviceError as error:
                return f"{reason}，下发失败 · {error}"
            # 同一空调的模式得到确认后才开机。执行结果由控制层落库。
            for _ in range(100):
                record = self._devices.command(device_id, request_id)
                if record and record.status == "succeeded":
                    executed = True
                    break
                if record and record.status in ("failed", "timed_out"):
                    return self._blocked(sample, device_id) or f"{reason}，未完成 · {record.reason}"
                await asyncio.sleep(0.05)
            else:
                return f"{reason}，等待确认，后续步骤暂停"
        return reason + ("，已确认" if executed else "，已是目标状态")
