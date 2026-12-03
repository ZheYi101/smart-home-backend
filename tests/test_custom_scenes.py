import asyncio
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from app.application.layout import CreateHome, Item, ManageLayout, Point, Room, SaveFloor
from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.devices import utc_now
from app.domain.scenes import CreateScene, RunScene, SaveScene, SceneActionInput, SceneError
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import MIGRATIONS, SCHEMA_VERSION, SQLiteDatabase


def place_devices(database: SQLiteDatabase) -> tuple[str, str]:
    layouts = ManageLayout(SQLiteLayoutRepository(database))
    home = layouts.create(CreateHome(name="测试户型", width_cm=800, depth_cm=600, floor_count=1))
    floor = layouts.floor(home.floors[0].id)
    room = Room(id="living", name="客厅", boundary=[
        Point(x_cm=x, y_cm=y) for x, y in [(0, 0), (800, 0), (800, 600), (0, 600)]
    ])
    floor = layouts.save_floor(floor.id, SaveFloor(
        revision=floor.revision, home_revision=floor.home_revision, rooms=[room], walls=[],
        items=[
            Item(id="lamp", furniture_type_id="builtin.lamp", name="灯具",
                 x_cm=100, y_cm=100, width_cm=30, depth_cm=30, height_cm=140),
            Item(id="ac", furniture_type_id="builtin.air-conditioner", name="空调",
                 x_cm=300, y_cm=100, width_cm=90, depth_cm=28, height_cm=28),
        ],
    ))
    device_ids = {item.id: item.device_id for item in floor.items}
    light_id, ac_id = device_ids["lamp"], device_ids["ac"]
    assert light_id and ac_id
    return light_id, ac_id


class CustomSceneTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = SQLiteDatabase(Path(temporary.name) / "scenes.sqlite3")
        self.database.initialize()
        self.light_id, _ = place_devices(self.database)
        self.events = EventBus()
        self.repository = SQLiteSceneRepository(self.database)
        self.devices = SQLiteDeviceRepository(self.database)
        control = DeviceControlService(self.devices, SimulatedDeviceAdapter(), self.events)
        self.addAsyncCleanup(control.shutdown)
        temperature = TemperatureService(
            SQLiteEnvironmentRepository(self.database), self.devices, control, self.events,
        )
        self.scenes = ManageScenes(self.repository, self.devices, control, temperature, self.events)

    async def test_create_reorder_rename_and_run_custom_scene(self) -> None:
        power = SceneActionInput(
            action_type="device_command", device_id=self.light_id, capability="power", value=True,
        )
        brightness = SceneActionInput(
            action_type="device_command", device_id=self.light_id, capability="brightness", value=45,
        )
        failing_action = power.model_copy(update={"device_id": "missing-device"})
        with self.assertRaisesRegex(SceneError, "设备不存在"):
            self.scenes.create(CreateScene(name="无效场景", enabled=True, actions=[failing_action]))
        self.assertEqual(len(self.repository.list_scenes()), 3)

        scene = self.scenes.create(CreateScene(name="  阅读  ", enabled=True, actions=[power, brightness]))
        self.assertEqual((scene.kind, scene.name), ("custom", "阅读"))
        other = self.scenes.create(CreateScene(name="休息", enabled=False))
        self.assertNotEqual(scene.id, other.id)
        self.assertEqual(self.scenes.get(other.id).actions, [])

        edited = self.scenes.save(scene.id, SaveScene(name="读书", enabled=True, actions=[brightness, power]))
        self.assertEqual([item.capability for item in edited.actions], ["brightness", "power"])
        queue = self.events.subscribe()
        accepted = self.scenes.run(scene.id, RunScene(request_id="run-custom"))
        async with asyncio.timeout(5):
            while True:
                event = await queue.get()
                if event["type"] == "scene.run" and event["data"]["status"] == "succeeded":
                    break
        self.events.unsubscribe(queue)
        self.scenes.save(scene.id, SaveScene(name="夜读", enabled=True, actions=[]))
        result = self.scenes.get_run(accepted.run_id)
        self.assertEqual((result.scene_name, result.scene_kind, result.status), ("读书", "custom", "succeeded"))
        self.assertEqual([step.details["capability"] for step in result.steps], ["brightness", "power"])

        by_id = {row.id: row for row in self.scenes.list()}
        self.assertEqual(by_id[scene.id].actions, [])
        self.assertEqual(by_id[other.id].actions, [])
        self.assertEqual(self.scenes.run(scene.id, RunScene(request_id="run-empty")).status, "skipped")

    async def test_preset_defaults_remain_until_explicitly_replaced(self) -> None:
        presets = {row.kind: row for row in self.scenes.list()}
        self.assertTrue(presets["home"].actions)
        saved = self.scenes.save(presets["home"].id, SaveScene(enabled=True, actions=[]))
        self.assertEqual(saved.name, "回家")
        listed = {row.kind: row for row in self.scenes.list()}
        self.assertEqual(listed["home"].actions, [])
        self.assertTrue(listed["sleep"].actions)


class CustomSceneMigrationTest(unittest.TestCase):
    def test_upgrade_preserves_scene_actions_history_and_temperature_session(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = SQLiteDatabase(Path(temporary) / "legacy.sqlite3")
            with closing(database.connect()) as connection:
                for migration in MIGRATIONS[:5]:
                    connection.executescript(migration.read_text(encoding="utf-8"))
            _, ac_id = place_devices(database)
            now = utc_now()
            with closing(database.connect()) as connection, connection:
                connection.execute("UPDATE scenes SET name = '旧回家', enabled = 0 WHERE id = 'scene-home'")
                connection.execute("""
                    INSERT INTO scene_actions (scene_id, position, action_type, device_id)
                    VALUES ('scene-home', 0, 'dynamic_temperature', ?)
                """, (ac_id,))
                connection.execute("""
                    INSERT INTO scene_runs (id, scene_id, request_id, actor_id, status, config_snapshot_json, created_at)
                    VALUES ('old-run', 'scene-home', 'old-request', 'system-demo', 'succeeded', '{"name":"旧回家"}', ?)
                """, (now,))
                connection.execute("""
                    INSERT INTO scene_run_steps (run_id, position, status) VALUES ('old-run', 0, 'succeeded')
                """)
                connection.execute("""
                    INSERT INTO temperature_sessions
                        (id, device_id, run_id, room_id, mode, target_c, calculation_json, started_at)
                    VALUES ('old-session', ?, 'old-run', 'living', 'cool', 26, '{}', ?)
                """, (ac_id, now))

            database.initialize()
            self.assertTrue(database.is_ready())
            repository = SQLiteSceneRepository(database)
            scene = repository.get_scene("scene-home")
            self.assertEqual((scene.name, scene.enabled, scene.actions[0].device_id), ("旧回家", False, ac_id))
            run = repository.get_run("old-run")
            self.assertEqual((run.scene_name, run.steps[0].status), ("旧回家", "succeeded"))
            with closing(database.connect()) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(connection.execute(
                    "SELECT run_id FROM temperature_sessions WHERE id = 'old-session'",
                ).fetchone()[0], "old-run")
