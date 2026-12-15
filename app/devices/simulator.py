import asyncio

from app.domain.devices import DeviceSnapshot


class DeviceOfflineError(Exception):
    pass


class DeviceFailureError(Exception):
    pass


class SimulatedDeviceAdapter:
    """进程内设备模拟器，执行能力和故障注入都由内存状态控制。"""

    def __init__(self) -> None:
        self._online: dict[str, bool] = {}
        self._fail_next: set[str] = set()
        self._delay_ms: dict[str, int] = {}

    def set_online(self, device_id: str, online: bool) -> None:
        self._online[device_id] = online

    def set_fault(self, device_id: str, fail_next: bool, delay_ms: int) -> None:
        if fail_next:
            self._fail_next.add(device_id)
        else:
            self._fail_next.discard(device_id)
        self._delay_ms[device_id] = delay_ms

    def fault(self, device_id: str) -> tuple[bool, int]:
        return device_id in self._fail_next, self._delay_ms.get(device_id, 150)

    async def execute(
        self,
        device: DeviceSnapshot,
        capability: str,
        value: object,
    ) -> dict[str, object]:
        online = self._online.get(device.device_id, device.online)
        if not online:
            raise DeviceOfflineError("设备离线")
        _, delay_ms = self.fault(device.device_id)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000)
        if device.device_id in self._fail_next:
            self._fail_next.discard(device.device_id)
            raise DeviceFailureError("模拟设备执行失败")
        return {capability: value}
