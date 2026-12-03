import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.sqlite import SQLiteDatabase


class TemperatureSessionRegressionTest(unittest.IsolatedAsyncioTestCase):
    """回归：会话启动时空调关闭，升温重查开启后必须采用会话目标温度。"""

    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        path = Path(self._temporary.name) / "smart-home-test.sqlite3"
        self.database = SQLiteDatabase(path)
        self.database.initialize()
        self._seed(path)

        self.environment = SQLiteEnvironmentRepository(self.database)
        self.devices = SQLiteDeviceRepository(self.database)
        self.events = EventBus()
        self.adapter = SimulatedDeviceAdapter()
        self.control = DeviceControlService(self.devices, self.adapter, self.events)
        self.temperature = TemperatureService(
            self.environment, self.devices, self.control, self.events,
        )
        self.addAsyncCleanup(self.control.shutdown)

    @staticmethod
    def _seed(path: Path) -> None:
        connection = sqlite3.connect(path)
        now = "2026-12-02T00:00:00.000Z"
        connection.execute(
            "INSERT INTO homes (id, name, boundary_json, default_floor_height_cm, revision) "
            "VALUES ('home-test', '测试房屋', '[{\"xCm\":0,\"yCm\":0}]', 280, 0)"
        )
        connection.execute(
            "INSERT INTO floors (id, home_id, level, name, revision, updated_at) "
            "VALUES ('floor-test', 'home-test', 0, '一层', 0, ?)",
            (now,),
        )
        connection.execute(
            "INSERT INTO rooms (id, floor_id, name, boundary_json) "
            "VALUES ('room-test', 'floor-test', '客厅', '[{\"xCm\":0,\"yCm\":0}]')"
        )
        connection.execute(
            "INSERT INTO items "
            "(id, floor_id, room_id, furniture_type_id, name, x_cm, y_cm, z_cm, "
            " rotation_deg, width_cm, depth_cm, height_cm, properties_json) "
            "VALUES ('item-test', 'floor-test', 'room-test', 'builtin.air-conditioner', "
            " '空调', 100, 100, 14, 0, 90, 28, 28, '{}')"
        )
        connection.execute(
            "INSERT INTO devices "
            "(id, item_id, device_type_id, online, state_json, version, updated_at) "
            "VALUES ('device-test', 'item-test', 'builtin.air_conditioner', 1, ?, 0, ?)",
            (
                '{"power": false, "mode": "cool", "targetTemperature": 24, "fanSpeed": "auto"}',
                now,
            ),
        )
        connection.execute(
            "INSERT INTO scene_runs "
            "(id, scene_id, request_id, actor_id, status, version, config_snapshot_json, "
            " context_json, created_at) "
            "VALUES ('run-test', 'scene-home', 'request-test', 'system-demo', "
            " 'succeeded', 0, '{}', '{}', ?)",
            (now,),
        )
        connection.commit()
        connection.close()

    async def test_recheck_turn_on_applies_session_target(self) -> None:
        self.environment.add_sample("room-test", 25.5, 36.0, 75.0, "summer", "test")
        device = self.devices.get("device-test")
        self.assertIsNotNone(device)

        details = await self.temperature.start(
            device,
            "room-test",
            "run-test",
            {"coolTargetC": 26, "heatTargetC": 20, "freshnessMinutes": 30},
        )
        self.assertEqual(details["targetC"], 26.0)
        snapshot = self.devices.get("device-test")
        self.assertIsNotNone(snapshot)
        self.assertFalse(snapshot.values["power"])
        self.assertEqual(snapshot.values["targetTemperature"], 24)

        session = self.environment.active_session_for_device("device-test")
        self.assertIsNotNone(session)
        self.assertEqual(session.target_c, 26.0)

        self.environment.add_sample("room-test", 28.0, 36.0, 75.0, "summer", "test")
        await self.temperature.recheck_room("room-test")

        snapshot = self.devices.get("device-test")
        self.assertIsNotNone(snapshot)
        self.assertTrue(snapshot.values["power"])
        self.assertEqual(snapshot.values["mode"], "cool")
        self.assertAlmostEqual(float(snapshot.values["targetTemperature"]), 26.0)

        session = self.environment.active_session_for_device("device-test")
        self.assertIsNotNone(session)
        self.assertIsNotNone(session.last_decision)
        self.assertEqual(session.last_decision["action"], "turn_on")
