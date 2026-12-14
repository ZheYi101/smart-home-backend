from collections import OrderedDict
from datetime import UTC, datetime

from app.application.adaptive import AdaptiveScene
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.domain.environment import (
    EnvironmentReading,
    EnvironmentSample,
    InjectEnvironment,
)
from app.domain.scenes import SceneError
from app.persistence.environment import SQLiteEnvironmentRepository
from app.policy import temperature as policy

DEFAULT_FRESHNESS_MINUTES = 30


class ManageEnvironment:
    def __init__(
        self,
        environment: SQLiteEnvironmentRepository,
        temperature: TemperatureService,
        events: EventBus,
        adaptive: AdaptiveScene,
    ) -> None:
        self._environment = environment
        self._temperature = temperature
        self._events = events
        self._adaptive = adaptive
        self._decisions: OrderedDict[int, list[str]] = OrderedDict()

    def latest(self) -> list[EnvironmentReading]:
        return [
            self._reading(room_id, room_name, sample)
            for room_id, room_name, sample in self._environment.latest_environment()
        ]

    async def inject(
        self, request: InjectEnvironment, actor_id: str | None = None,
    ) -> EnvironmentReading:
        if not self._environment.room_exists(request.room_id):
            raise SceneError("ROOM_NOT_FOUND", "房间不存在", 404, roomId=request.room_id)
        sample = self._environment.add_sample(
            request.room_id,
            request.indoor_temperature,
            request.outdoor_temperature,
            request.humidity_percent,
            request.season,
            "simulation",
            illuminance_lux=request.illuminance_lux,
            occupied=request.occupied,
        )
        room_name = dict(self._environment.rooms()).get(request.room_id, request.room_id)
        self._temperature.schedule_recheck(request.room_id)
        if request.adaptive and sample.sample_id is not None:
            decisions = await self._adaptive.run(sample, actor_id)
            self._decisions[sample.sample_id] = decisions
            while len(self._decisions) > 256:
                self._decisions.popitem(last=False)
        reading = self._reading(request.room_id, room_name, sample)
        latest = self._environment.latest_for_room(request.room_id)
        if latest and latest.sample_id == sample.sample_id:
            self._events.publish("env.updated", reading.model_dump(by_alias=True))
        return reading

    def _reading(
        self, room_id: str, room_name: str, sample: EnvironmentSample | None,
    ) -> EnvironmentReading:
        now = datetime.now(UTC)
        if sample is None:
            return EnvironmentReading(room_id=room_id, room_name=room_name)
        season = sample.season or policy.season_for_month(now.month)
        age = policy.age_seconds(sample.observed_at, now)
        return EnvironmentReading(
            room_id=room_id,
            room_name=room_name,
            sample_id=sample.sample_id,
            illuminance_lux=sample.illuminance_lux,
            occupied=sample.occupied,
            decisions=self._decisions.get(sample.sample_id or 0, []),
            indoor_temperature=sample.indoor_temperature,
            outdoor_temperature=sample.outdoor_temperature,
            humidity_percent=sample.humidity_percent,
            season=season,
            observed_at=sample.observed_at,
            source=sample.source,
            stale=age > DEFAULT_FRESHNESS_MINUTES * 60,
            age_seconds=age,
        )
