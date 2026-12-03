import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.devices import DeviceError
from app.domain.scenes import (
    CreateScene,
    SaveScene,
    SceneActionInput,
    SceneConditions,
    SceneError,
)
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import SQLiteDatabase


class CustomSceneCreationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        path = Path(self._temporary.name) / "smart-home-test.sqlite3"
        self.database = SQLiteDatabase(path)
        self.database.initialize()
        self._seed(path)

        self.scenes = SQLiteSceneRepository(self.database)
        self.devices = SQLiteDeviceRepository(self.database)
        self.environment = SQLiteEnvironmentRepository(self.database)
        self.events = EventBus()
        self.adapter = SimulatedDeviceAdapter()
        self.control = DeviceControlService(self.devices, self.adapter, self.events)
        self.temperature = TemperatureService(
            self.environment, self.devices, self.control, self.events,
        )
        self.manage = ManageScenes(
            self.scenes, self.devices, self.control, self.temperature, self.events,
        )
        self.addAsyncCleanup(self.control.shutdown)

    @staticmethod
    def _seed(path: Path) -> None:
        connection = sqlite3.connect(path)
        now = "2026-12-03T00:00:00.000Z"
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
            "VALUES ('item-test', 'floor-test', 'room-test', 'builtin.lamp', "
            " '客厅灯', 100, 100, 70, 0, 30, 30, 140, '{}')"
        )
        connection.execute(
            "INSERT INTO devices "
            "(id, item_id, device_type_id, online, state_json, version, updated_at) "
            "VALUES ('device-test', 'item-test', 'builtin.light', 1, ?, 0, ?)",
            ('{"power": false, "brightness": 80, "colorTemperature": 4000}', now),
        )
        connection.commit()
        connection.close()

    def _create_request(self) -> CreateScene:
        return CreateScene(
            name="观影模式",
            enabled=True,
            conditions=SceneConditions(
                require_confirmed_empty=False, require_any_device_online=True,
            ),
            actions=[
                SceneActionInput(
                    action_type="device_command",
                    device_id="device-test",
                    capability="power",
                    value=True,
                ),
                SceneActionInput(
                    action_type="device_command",
                    device_id="device-test",
                    capability="brightness",
                    value=30,
                    delay_ms=200,
                ),
            ],
        )

    async def test_create_custom_scene_and_list(self) -> None:
        scene = self.manage.create(self._create_request())

        self.assertTrue(scene.id.startswith("scene-"))
        self.assertEqual(scene.kind, "custom")
        self.assertEqual(scene.name, "观影模式")
        self.assertTrue(scene.enabled)
        self.assertEqual([action.capability for action in scene.actions], ["power", "brightness"])
        self.assertEqual([action.value for action in scene.actions], [True, 30])
        self.assertEqual(scene.actions[0].device_name, "客厅灯")
        self.assertEqual(scene.actions[0].room_id, "room-test")

        scenes = self.manage.list()
        self.assertEqual([item.kind for item in scenes], ["home", "away", "sleep", "custom"])
        custom = next(item for item in scenes if item.id == scene.id)
        self.assertEqual(len(custom.actions), 2)

        updated = self.manage.save(scene.id, SaveScene(
            enabled=False,
            conditions=SceneConditions(require_any_device_online=False),
            actions=[SceneActionInput(
                action_type="device_command",
                device_id="device-test",
                capability="power",
                value=False,
            )],
        ))
        self.assertFalse(updated.enabled)
        self.assertEqual(len(updated.actions), 1)
        self.assertFalse(updated.actions[0].value)

    async def test_rejects_invalid_scene(self) -> None:
        blank = self._create_request().model_copy(update={"name": "   "})
        with self.assertRaises(SceneError) as context:
            self.manage.create(blank)
        self.assertEqual(context.exception.code, "INVALID_SCENE_NAME")

        invalid = self._create_request().model_copy(update={
            "actions": [SceneActionInput(
                action_type="device_command",
                device_id="device-test",
                capability="not-a-capability",
                value=True,
            )],
        })
        with self.assertRaises(DeviceError):
            self.manage.create(invalid)
