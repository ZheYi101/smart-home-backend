import asyncio
from collections.abc import Callable
from typing import Protocol

from app.control.events import EventBus
from app.devices.simulator import DeviceFailureError, DeviceOfflineError, SimulatedDeviceAdapter
from app.domain.devices import (
    CommandRecord,
    CommandRequest,
    CommandSubmit,
    CommandView,
    DeviceError,
    DeviceSnapshot,
)


class DeviceRepository(Protocol):
    def get(self, device_id: str) -> DeviceSnapshot | None: ...

    def capability(self, device_id: str, capability: str) -> dict | None: ...

    def command(self, device_id: str, request_id: str) -> CommandRecord | None: ...

    def create_command(
        self,
        device_id: str,
        request_id: str,
        capability: str,
        value: object,
        source: str = "manual",
        actor_id: str | None = None,
        environment_sample_id: int | None = None,
    ) -> tuple[CommandRecord, bool]: ...

    def set_command_status(
        self, device_id: str, request_id: str, status: str, reason: str | None = None
    ) -> None: ...

    def apply_state(
        self, device_id: str, values: dict[str, object], command_request_id: str | None = None,
        expected_room_id: str | None = None,
    ) -> DeviceSnapshot: ...


class DeviceControlService:
    def __init__(
        self,
        repository: DeviceRepository,
        adapter: SimulatedDeviceAdapter,
        events: EventBus,
        timeout_seconds: float = 3.0,
    ) -> None:
        self._repository = repository
        self._adapter = adapter
        self._events = events
        self._timeout = timeout_seconds
        self._locks: dict[str, asyncio.Lock] = {}
        self._intents: dict[str, int] = {}
        self._tasks: set[asyncio.Task] = set()
        self.on_manual_success: Callable[[DeviceSnapshot], None] | None = None

    def begin_intent(self, device_id: str) -> Callable[[], bool]:
        """同一台设备上，较新的用户操作取代先前场景尚未执行的步骤。"""
        version = self._intents.get(device_id, 0) + 1
        self._intents[device_id] = version
        return lambda: self._intents.get(device_id) == version

    def validate(
        self,
        device_id: str,
        capability_key: str,
        value: object,
    ) -> tuple[DeviceSnapshot, dict]:
        """校验设备、能力与参数，供命令提交和场景配置共用。"""
        device = self._repository.get(device_id)
        if device is None:
            raise DeviceError("DEVICE_NOT_FOUND", "设备不存在", 404, deviceId=device_id)
        capability = self._repository.capability(device_id, capability_key)
        if capability is None:
            raise DeviceError("UNKNOWN_CAPABILITY", "设备不支持该能力", 422,
                              capability=capability_key)
        if not capability["writable"]:
            raise DeviceError("CAPABILITY_READ_ONLY", "该能力只读", 422,
                              capability=capability_key)
        self._validate_value(capability, value)
        return device, capability

    async def submit(
        self,
        device_id: str,
        request: CommandRequest,
        source: str = "manual",
        *,
        actor_id: str | None = None,
        is_current: Callable[[], bool] | None = None,
        environment_sample_id: int | None = None,
    ) -> CommandSubmit:
        device, _ = self.validate(device_id, request.capability, request.value)

        existing = self._repository.command(device_id, request.request_id)
        if existing is not None:
            self._require_same_intent(existing, request, source, actor_id)
            return CommandSubmit(command=self._view(existing), created=False)

        self._check_lock_state(device, request.capability, request.value)
        if not device.online:
            raise DeviceError("DEVICE_OFFLINE", "设备离线，无法下发命令", 409, deviceId=device_id)

        record, created = self._repository.create_command(
            device_id, request.request_id, request.capability, request.value, source, actor_id, environment_sample_id,
        )
        self._require_same_intent(record, request, source, actor_id)
        if not created:
            return CommandSubmit(command=self._view(record), created=False)

        if source == "manual":
            self.begin_intent(device_id)
        task = asyncio.create_task(self._run(device, record, is_current))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return CommandSubmit(command=self._view(record), created=True)

    async def shutdown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _run(
        self,
        device: DeviceSnapshot,
        record: CommandRecord,
        is_current: Callable[[], bool] | None,
    ) -> None:
        async with self._lock_for(device.device_id):
            if is_current is not None and not is_current():
                self._fail(device.device_id, record.request_id, "failed", "命令已被更新的控制操作取消")
                return
            # 排队期间前一条命令可能刚开窗或刚上锁。以拿到设备锁后的确认值为准。
            try:
                latest, _ = self.validate(device.device_id, record.capability, record.value)
                self._check_lock_state(latest, record.capability, record.value)
                if not latest.online:
                    raise DeviceError("DEVICE_OFFLINE", "设备离线", 409)
            except DeviceError as error:
                self._fail(device.device_id, record.request_id, "failed", str(error))
                return
            self._repository.set_command_status(device.device_id, record.request_id, "running")
            self._publish_command(device.device_id, record.request_id, "running")
            try:
                values = await asyncio.wait_for(
                    self._adapter.execute(latest, record.capability, record.value),
                    timeout=self._timeout,
                )
                if is_current is not None and not is_current():
                    self._fail(device.device_id, record.request_id, "failed", "命令已被更新的控制操作取消")
                    return
                snapshot = self._repository.apply_state(
                    device.device_id, values, command_request_id=record.request_id,
                    expected_room_id=device.room_id if is_current is not None else None,
                )
                self._events.publish("device.state", snapshot.model_dump(by_alias=True))
                self._publish_command(device.device_id, record.request_id, "succeeded")
                if record.source == "manual" and self.on_manual_success is not None:
                    # 联动计时及其通知与已经确认的设备命令分开处理。
                    asyncio.get_running_loop().call_soon(self.on_manual_success, snapshot)
            except asyncio.TimeoutError:
                self._fail(device.device_id, record.request_id, "timed_out", "设备确认超时")
            except DeviceOfflineError:
                self._fail(device.device_id, record.request_id, "failed", "设备离线")
            except DeviceFailureError as error:
                self._events.publish("simulation.changed", {"deviceId": device.device_id})
                self._fail(device.device_id, record.request_id, "failed", str(error))
            except Exception as error:  # noqa: BLE001 - command failures must be recorded
                self._fail(device.device_id, record.request_id, "failed", f"执行失败：{error}")

    def _lock_for(self, device_id: str) -> asyncio.Lock:
        lock = self._locks.get(device_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[device_id] = lock
        return lock

    def _fail(self, device_id: str, request_id: str, status: str, reason: str) -> None:
        self._repository.set_command_status(device_id, request_id, status, reason)
        self._publish_command(device_id, request_id, status, reason)

    def _publish_command(
        self,
        device_id: str,
        request_id: str,
        status: str,
        reason: str | None = None,
    ) -> None:
        data: dict[str, object] = {
            "requestId": request_id,
            "deviceId": device_id,
            "status": status,
        }
        if reason is not None:
            data["reason"] = reason
        self._events.publish("device.command", data)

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

    @staticmethod
    def _check_lock_state(device: DeviceSnapshot, key: str, value: object) -> None:
        if device.type_id not in ("builtin.smart-door", "builtin.motorized-window"):
            return
        opening = device.values.get("opening", 0)
        is_open = device.values.get("open") is True or (isinstance(opening, (float, int)) and opening > 0)
        wants_open = (key == "open" and value is True) or (
            key == "opening" and isinstance(value, (float, int)) and value > 0
        )
        if wants_open and device.values.get("locked") is True:
            raise DeviceError("DEVICE_LOCKED", "请先解锁再打开", 409, deviceId=device.device_id)
        if key == "locked" and value is True and is_open:
            raise DeviceError("DEVICE_MUST_BE_CLOSED", "请完全关闭再上锁", 409, deviceId=device.device_id)

    @staticmethod
    def _require_same_intent(
        record: CommandRecord, request: CommandRequest, source: str, actor_id: str | None,
    ) -> None:
        if (record.actor_id != actor_id or record.source != source
                or record.capability != request.capability or record.value != request.value):
            raise DeviceError("REQUEST_ID_CONFLICT", "同一请求标识不能携带不同意图", 409,
                              requestId=request.request_id)

    @staticmethod
    def _validate_value(capability: dict, value: object) -> None:
        value_type = capability["value_type"]
        if value_type == "boolean":
            if not isinstance(value, bool):
                raise DeviceError("INVALID_CAPABILITY_VALUE", "布尔能力必须是 true 或 false", 422,
                                  capability=capability["key"])
            return
        if value_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DeviceError("INVALID_CAPABILITY_VALUE", "数值能力必须是数字", 422,
                                  capability=capability["key"])
            minimum = capability.get("minimum")
            maximum = capability.get("maximum")
            if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
                raise DeviceError("INVALID_CAPABILITY_VALUE", "数值能力超出范围", 422,
                                  capability=capability["key"], minimum=minimum, maximum=maximum)
            return
        options = capability.get("options") or []
        if not isinstance(value, str) or value not in options:
            raise DeviceError("INVALID_CAPABILITY_VALUE", "枚举能力值不在候选项中", 422,
                              capability=capability["key"], options=options)
