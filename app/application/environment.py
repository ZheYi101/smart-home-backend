import asyncio
from datetime import UTC, datetime

from app.application.adaptive import AdaptiveScene
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.domain.devices import DeviceSnapshot, utc_now
from app.domain.environment import (
    AutomationRun, AutomationTrigger, EnvironmentHistory, EnvironmentReading, EnvironmentSample,
    InjectEnvironment, ManualHold, RoomAutomation,
)
from app.domain.scenes import SceneError
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.policy import adaptive, temperature as policy


class ManageEnvironment:
    def __init__(
        self,
        environment: SQLiteEnvironmentRepository,
        temperature: TemperatureService,
        events: EventBus,
        scene: AdaptiveScene,
        devices: SQLiteDeviceRepository,
    ) -> None:
        self._environment = environment
        self._temperature = temperature
        self._events = events
        self._adaptive = scene
        self._devices = devices
        self._timers: dict[str, tuple[str, asyncio.TimerHandle]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def latest(self) -> list[EnvironmentReading]:
        rows = self._environment.latest_environment()
        durations = {room: rules.manual_minutes for room, _, rules, _, _ in rows if rules.enabled}
        holds = self._devices.manual_holds(durations)
        return [self._reading(*row, holds.get(row[0], [])) for row in rows]

    def _settings(self, room_id: str) -> RoomAutomation:
        settings = self._environment.settings(room_id)
        if settings is None:
            raise SceneError("ROOM_NOT_FOUND", "房间不存在", 404, roomId=room_id)
        return settings

    def _current(self, room_id: str) -> EnvironmentReading:
        for reading in self.latest():
            if reading.room_id == room_id:
                return reading
        raise SceneError("ROOM_NOT_FOUND", "房间不存在", 404, roomId=room_id)

    def history(self, room_id: str, limit: int) -> EnvironmentHistory:
        self._settings(room_id)
        return EnvironmentHistory(items=self._environment.history(room_id, limit))

    async def configure(
        self, room_id: str, settings: RoomAutomation, actor_id: str,
    ) -> EnvironmentReading:
        self._settings(room_id)
        saved = self._environment.set_settings(room_id, settings)
        if saved is None:
            raise SceneError("RULES_CHANGED", "其他页面已更新房间规则，请刷新后重试", 409)
        sample = self._environment.latest_for_room(room_id)
        if saved.enabled and sample:
            await self._evaluate(sample, actor_id, saved, "settings")
        return self._publish(room_id)

    async def resume(
        self, room_id: str, device_id: str, version: int, actor_id: str,
    ) -> EnvironmentReading:
        current = self._current(room_id)
        if not current.automation.enabled:
            raise SceneError("RULES_DISABLED", "请先开启房间联动", 409)
        if not any(h.device_id == device_id and h.version == version for h in current.holds) or not (
            self._devices.resume_automation(room_id, device_id, version)
        ):
            raise SceneError("HOLD_CHANGED", "手动接管状态已变化，请刷新后重试", 409)
        sample = self._environment.latest_for_room(room_id)
        if sample:
            await self._evaluate(sample, actor_id, current.automation, "resume", device_id)
        return self._publish(room_id)

    async def inject(
        self, request: InjectEnvironment, actor_id: str | None = None,
    ) -> EnvironmentReading:
        settings = self._settings(request.room_id)
        sample = self._environment.add_sample(
            request.room_id, request.indoor_temperature, request.outdoor_temperature,
            request.humidity_percent, request.season, "simulation",
            illuminance_lux=request.illuminance_lux, occupied=request.occupied,
        )
        if settings.enabled or request.adaptive:
            await self._evaluate(sample, actor_id, settings, "reading" if settings.enabled else "once")
        else:
            self._temperature.schedule_recheck(request.room_id)
        # 并发更新时只广播当前版本的读数和规则，不让迟到的确认覆盖新结果。
        return self._publish(request.room_id)

    async def _evaluate(
        self, sample: EnvironmentSample, actor_id: str | None, settings: RoomAutomation,
        trigger: AutomationTrigger, only_device: str | None = None,
    ) -> None:
        if only_device is None and not policy.is_stale(sample.observed_at, adaptive.FRESH_MINUTES):
            if adaptive.vacant(sample, settings):
                self._temperature.end_for_vacancy(sample.room_id)
            elif trigger in ("once", "reading"):
                self._temperature.schedule_recheck(sample.room_id)
        await self._adaptive.evaluate(sample, actor_id, settings, trigger, only_device)

    def _publish(self, room_id: str) -> EnvironmentReading:
        current = self._current(room_id)
        self._watch(current)
        self._events.publish("env.updated", current.model_dump(by_alias=True))
        return current

    def manual_confirmed(self, device: DeviceSnapshot) -> None:
        if self._closed or device.type_id not in adaptive.ELIGIBLE or not device.room_id:
            return
        settings = self._environment.settings(device.room_id)
        if settings and settings.enabled:
            self._publish(device.room_id)

    def restore_timers(self) -> None:
        for current in self.latest():
            self._watch(current)

    def _watch(self, current: EnvironmentReading) -> None:
        for key, (room_id, timer) in list(self._timers.items()):
            if room_id == current.room_id:
                timer.cancel()
                del self._timers[key]
        if self._closed:
            return
        for hold in current.holds:
            seconds = (datetime.fromisoformat(hold.until) - datetime.now(UTC)).total_seconds()
            previous = self._timers.pop(hold.device_id, None)
            if previous:
                previous[1].cancel()
            timer = asyncio.get_running_loop().call_later(
                max(0.0, seconds) + 0.01, self._on_expiry, current.room_id, hold,
            )
            self._timers[hold.device_id] = (current.room_id, timer)

    def _on_expiry(self, room_id: str, hold: ManualHold) -> None:
        self._timers.pop(hold.device_id, None)
        task = asyncio.create_task(self._expire(room_id, hold))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _expire(self, room_id: str, hold: ManualHold) -> None:
        settings = self._environment.settings(room_id)
        device = self._devices.get(hold.device_id)
        if not settings or not settings.enabled or not device or device.room_id != room_id:
            return
        sample = self._environment.latest_for_room(room_id)
        if sample and not self._devices.manual_override(hold.device_id, settings.manual_minutes * 60):
            await self._evaluate(sample, None, settings, "expired", hold.device_id)
        if self._environment.room_exists(room_id):
            self._publish(room_id)

    async def shutdown(self) -> None:
        self._closed = True
        for _, timer in self._timers.values():
            timer.cancel()
        self._timers.clear()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    @staticmethod
    def _reading(
        room_id: str, room_name: str, settings: RoomAutomation, sample: EnvironmentSample | None,
        run: AutomationRun | None, holds: list[ManualHold],
    ) -> EnvironmentReading:
        if sample is None:
            return EnvironmentReading(as_of=utc_now(), room_id=room_id, room_name=room_name, automation=settings, holds=holds)
        now = datetime.now(UTC)
        age = policy.age_seconds(sample.observed_at, now)
        return EnvironmentReading(
            **sample.model_dump(exclude={"season"}), as_of=utc_now(),
            room_name=room_name, season=sample.season or policy.season_for_month(now.month),
            stale=age > adaptive.FRESH_MINUTES * 60, age_seconds=age,
            automation=settings, holds=holds, last_run=run,
            decisions=[entry.summary() for entry in run.results] if run else [],
        )
