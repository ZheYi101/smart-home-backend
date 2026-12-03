from datetime import UTC, datetime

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
    ) -> None:
        self._environment = environment
        self._temperature = temperature
        self._events = events

    def latest(self) -> list[EnvironmentReading]:
        return [
            self._reading(room_id, room_name, sample)
            for room_id, room_name, sample in self._environment.latest_environment()
        ]

    def inject(self, request: InjectEnvironment) -> EnvironmentReading:
        if not self._environment.room_exists(request.room_id):
            raise SceneError("ROOM_NOT_FOUND", "房间不存在", 404, roomId=request.room_id)
        sample = self._environment.add_sample(
            request.room_id,
            request.indoor_temperature,
            request.outdoor_temperature,
            request.humidity_percent,
            request.season,
            "simulation",
        )
        room_name = dict(self._environment.rooms()).get(request.room_id, request.room_id)
        reading = self._reading(request.room_id, room_name, sample)
        self._events.publish("env.updated", reading.model_dump(by_alias=True))
        self._temperature.schedule_recheck(request.room_id)
        return reading

    @staticmethod
    def _reading(room_id: str, room_name: str, sample: EnvironmentSample | None) -> EnvironmentReading:
        now = datetime.now(UTC)
        if sample is None:
            return EnvironmentReading(room_id=room_id, room_name=room_name)
        season = sample.season or policy.season_for_month(now.month)
        age = policy.age_seconds(sample.observed_at, now)
        return EnvironmentReading(
            room_id=room_id,
            room_name=room_name,
            indoor_temperature=sample.indoor_temperature,
            outdoor_temperature=sample.outdoor_temperature,
            humidity_percent=sample.humidity_percent,
            season=season,
            observed_at=sample.observed_at,
            source=sample.source,
            stale=age > DEFAULT_FRESHNESS_MINUTES * 60,
            age_seconds=age,
        )
