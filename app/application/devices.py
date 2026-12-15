from collections.abc import Callable

from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.devices import (
    CommandRecord,
    CommandRequest,
    CommandSubmit,
    CommandView,
    DeviceError,
    DeviceSnapshot,
    HistoryView,
)
from app.persistence.devices import SQLiteDeviceRepository


class ManageDevices:
    def __init__(
        self,
        repository: SQLiteDeviceRepository,
        control: DeviceControlService,
        adapter: SimulatedDeviceAdapter,
        events: EventBus,
        on_manual_command: Callable[[str], None] | None = None,
    ) -> None:
        self._repository = repository
        self._control = control
        self._adapter = adapter
        self._events = events
        self._on_manual_command = on_manual_command

    def list(
        self,
        floor_id: str | None = None,
        room_id: str | None = None,
        type_id: str | None = None,
    ) -> list[DeviceSnapshot]:
        return self._repository.list(floor_id, room_id, type_id)

    def snapshot(self, device_id: str) -> DeviceSnapshot:
        device = self._repository.get(device_id)
        if device is None:
            raise DeviceError("DEVICE_NOT_FOUND", "设备不存在", 404, deviceId=device_id)
        return device

    def command(self, device_id: str, request_id: str) -> CommandView:
        if self._repository.get(device_id) is None:
            raise DeviceError("DEVICE_NOT_FOUND", "设备不存在", 404, deviceId=device_id)
        record = self._repository.command(device_id, request_id)
        if record is None:
            raise DeviceError("COMMAND_NOT_FOUND", "命令不存在", 404,
                              deviceId=device_id, requestId=request_id)
        return self._view(record)

    def history(
        self,
        device_id: str,
        from_iso: str | None = None,
        to_iso: str | None = None,
        limit: int = 50,
    ) -> HistoryView:
        if self._repository.get(device_id) is None:
            raise DeviceError("DEVICE_NOT_FOUND", "设备不存在", 404, deviceId=device_id)
        return HistoryView(items=self._repository.history(device_id, from_iso, to_iso, limit))

    async def submit(
        self, device_id: str, request: CommandRequest, *, actor_id: str | None = None,
    ) -> CommandSubmit:
        result = await self._control.submit(device_id, request, actor_id=actor_id)
        if result.created and self._on_manual_command is not None:
            self._on_manual_command(device_id)
        return result

    def set_online(self, device_id: str, online: bool) -> DeviceSnapshot:
        self.snapshot(device_id)
        snapshot = self._repository.set_online(device_id, online)
        self._adapter.set_online(device_id, online)
        self._events.publish("device.state", snapshot.model_dump(by_alias=True))
        return snapshot

    def fault(self, device_id: str) -> dict:
        self.snapshot(device_id)
        fail_next, delay_ms = self._adapter.fault(device_id)
        return {"deviceId": device_id, "failNext": fail_next, "delayMs": delay_ms}

    def set_fault(self, device_id: str, fail_next: bool, delay_ms: int) -> dict:
        self.snapshot(device_id)
        self._adapter.set_fault(device_id, fail_next, delay_ms)
        self._events.publish("simulation.changed", {"deviceId": device_id})
        return {"deviceId": device_id, "failNext": fail_next, "delayMs": delay_ms}

    @staticmethod
    def _view(record: CommandRecord) -> CommandView:
        return CommandView(
            request_id=record.request_id,
            device_id=record.device_id,
            status=record.status,
            capability=record.capability,
            value=record.value,
            reason=record.reason,
        )
