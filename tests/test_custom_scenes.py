import asyncio
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.application.layout import (
    CreateHome,
    Dimensions,
    Doorway,
    FloorPosition,
    Item,
    LayoutError,
    ManageLayout,
    Point,
    Room,
    SaveFloor,
    Wall,
    WallPosition,
    Window,
)
from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.scenes import CreateScene, RunScene, SaveScene, SceneActionInput, SceneError
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import MIGRATIONS, SCHEMA_VERSION, SQLiteDatabase


def _point(x: float, y: float) -> Point:
    return Point(x_cm=x, y_cm=y)


def place_devices(database: SQLiteDatabase, floor_count: int = 1) -> tuple[str, str]:
    layouts = ManageLayout(SQLiteLayoutRepository(database))
    home = layouts.create(CreateHome(name="测试户型", width_cm=800, depth_cm=600, floor_count=floor_count))
    floor = layouts.floor(home.floors[0].id)
    room = Room(
        id="living",
        name="客厅",
        room_type="living",
        floor_offset_cm=0,
        ceiling_height_cm=280,
        vertices=[_point(x, y) for x, y in [(0, 0), (800, 0), (800, 600), (0, 600)]],
    )
    wall = Wall(
        id="wall-living",
        start=_point(0, 0),
        end=_point(800, 0),
        thickness_cm=14,
        height_cm=280,
    )
    floor = layouts.save_floor(floor.id, SaveFloor(
        revision=floor.revision,
        home_revision=floor.home_revision,
        rooms=[room],
        walls=[wall],
        doorways=[],
        windows=[],
        items=[
            Item(
                id="lamp",
                item_type_id="builtin.lamp",
                name="灯具",
                anchor_type="floor",
                room_id="living",
                dimensions=Dimensions(width_cm=30, depth_cm=30, height_cm=140),
                position=FloorPosition(x_cm=100, y_cm=100, z_cm=70),
            ),
            Item(
                id="ac",
                item_type_id="builtin.air-conditioner",
                name="空调",
                anchor_type="wall",
                room_id="living",
                wall_id="wall-living",
                dimensions=Dimensions(width_cm=90, depth_cm=28, height_cm=28),
                position=WallPosition(offset_cm=300, z_cm=220),
            ),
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
        self.light_id, _ = place_devices(self.database, floor_count=2)
        self.events = EventBus()
        layout_repository = SQLiteLayoutRepository(self.database)
        self.repository = SQLiteSceneRepository(self.database, layout_repository.item_locations)
        self.devices = SQLiteDeviceRepository(self.database, layout_repository.item_locations)
        self.control = control = DeviceControlService(self.devices, SimulatedDeviceAdapter(), self.events)
        self.addAsyncCleanup(control.shutdown)
        temperature = TemperatureService(
            SQLiteEnvironmentRepository(self.database), self.devices, control, self.events,
        )
        self.scenes = ManageScenes(self.repository, self.devices, control, temperature, self.events)

    async def test_manual_adjustment_wins_over_pending_sleep_step(self):
        from app.domain.devices import CommandRequest

        scene = self.scenes.create(CreateScene(name="延时熄灯", enabled=True, actions=[
            SceneActionInput(action_type="device_command", device_id=self.light_id, capability="power",
                             value=False, delay_ms=600),
        ]))
        run = self.scenes.run(scene.id, RunScene(request_id="sleep"))
        await self.control.submit(self.light_id, CommandRequest(request_id="keep-on", capability="power", value=True))
        async with asyncio.timeout(4):
            while self.scenes.get_run(run.run_id).status in ("running", "pending") or (
                self.devices.command(self.light_id, "keep-on").status != "succeeded"
            ):
                await asyncio.sleep(.05)
        outcome = self.scenes.get_run(run.run_id)
        self.assertEqual(outcome.status, "skipped")
        self.assertIn("接管", outcome.steps[0].reason)
        self.assertTrue(self.devices.get(self.light_id).values["power"])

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
        self.assertNotEqual(self.light_id, "lamp")
        self.assertEqual([action.room_id for action in scene.actions], ["living", "living"])
        self.assertEqual(self.scenes.get(scene.id).actions[0].room_id, "living")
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
        self.assertEqual([step.details["roomId"] for step in result.steps], ["living", "living"])

        by_id = {row.id: row for row in self.scenes.list()}
        self.assertEqual(by_id[scene.id].actions, [])
        self.assertEqual(by_id[other.id].actions, [])
        self.assertEqual(self.scenes.run(scene.id, RunScene(request_id="run-empty")).status, "skipped")

    def place_upstairs(self) -> None:
        layouts = ManageLayout(SQLiteLayoutRepository(self.database))
        floor = layouts.floors()[1]
        # 设备、房间名故意不匹配用途，且按名字排序时先遇到卧室灯。
        rooms, items = [], []
        for index, room_type in enumerate(("bedroom", "hall", "living")):
            x = index * 250
            rooms.append(Room(
                id=f"upper-{room_type}", room_type=room_type, name=f"空间 {index}",
                floor_offset_cm=0, ceiling_height_cm=280,
                vertices=[_point(x, 0), _point(x + 250, 0), _point(x + 250, 600), _point(x, 600)],
            ))
            items.append(Item(
                id=f"lamp-{index}", item_type_id="builtin.lamp", name=f"A{index}",
                anchor_type="floor", room_id=rooms[-1].id,
                dimensions=Dimensions(width_cm=30, depth_cm=30, height_cm=140),
                position=FloorPosition(x_cm=x + 100, y_cm=100, z_cm=70),
            ))
        layouts.save_floor(floor.id, SaveFloor(
            revision=floor.revision, home_revision=floor.home_revision, rooms=rooms, items=items,
        ))

    async def test_presets_prefer_room_type_then_floor_order(self) -> None:
        self.place_upstairs()
        self.assertEqual(self.devices.list()[0].name, "A0")
        with patch.object(self.devices, "preset_candidates", wraps=self.devices.preset_candidates) as read:
            presets = {scene.kind: scene.actions for scene in self.scenes.list()}
            read.assert_called_once()
        self.assertEqual(
            [(a.room_id, a.capability, a.value) for a in presets["home"]],
            [("upper-hall", "power", True), ("living", "power", True),
             ("living", "brightness", 70), ("living", None, None)],
        )
        self.assertEqual(presets["home"][-1].action_type, "dynamic_temperature")
        self.assertEqual(
            [(a.room_id, a.action_type) for a in presets["away"]],
            [("upper-hall", "device_command"), ("living", "device_command"),
             ("living", "stop_temperature")],
        )
        self.assertEqual(
            [(a.room_id, a.capability, a.value, a.delay_ms) for a in presets["sleep"]],
            [("upper-hall", "power", False, 0), ("living", "power", False, 0),
             ("upper-bedroom", "brightness", 20, 0), ("upper-bedroom", "colorTemperature", 2700, 0),
             ("upper-bedroom", "power", False, 5000)],
        )

    async def test_existing_actions_stay_bound_after_new_floor_is_furnished(self) -> None:
        presets = {row.kind: row for row in self.scenes.list()}
        self.assertEqual(
            [(a.device_id, a.capability) for a in presets["sleep"].actions],
            [(self.light_id, key) for key in ("brightness", "colorTemperature", "power")],
        )
        self.place_upstairs()
        with patch.object(self.devices, "preset_candidates") as read:
            self.assertEqual({row.kind: row for row in self.scenes.list()}, presets)
            read.assert_not_called()

    async def test_preset_defaults_remain_until_explicitly_replaced(self) -> None:
        presets = {row.kind: row for row in self.scenes.list()}
        self.assertTrue(presets["home"].actions)
        self.assertEqual({action.room_id for action in presets["home"].actions}, {"living"})
        saved = self.scenes.save(presets["home"].id, SaveScene(enabled=True, actions=[]))
        self.assertEqual(saved.name, "回家")
        listed = {row.kind: row for row in self.scenes.list()}
        self.assertEqual(listed["home"].actions, [])
        self.assertTrue(listed["sleep"].actions)


class LayoutJsonTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = SQLiteDatabase(Path(temporary.name) / "layout.sqlite3")
        self.database.initialize()
        self.layouts = ManageLayout(SQLiteLayoutRepository(self.database))

    def test_archived_room_cannot_reappear_with_old_readings(self) -> None:
        place_devices(self.database)
        floor = self.layouts.read().floors[0]
        empty = self.layouts.save_floor(floor.id, SaveFloor(
            revision=floor.revision, home_revision=floor.home_revision,
        ))
        with self.assertRaises(LayoutError) as failed:
            self.layouts.save_floor(floor.id, SaveFloor(
                revision=empty.revision, home_revision=empty.home_revision, rooms=floor.rooms,
            ))
        self.assertEqual(failed.exception.code, "ROOM_ARCHIVED")
        self.assertEqual(self.layouts.floor(floor.id), empty)

    def test_round_trip_preserves_openings_anchors_and_devices(self) -> None:
        home = self.layouts.create(CreateHome(name="两层测试", width_cm=800, depth_cm=600, floor_count=1))
        floor = self.layouts.floor(home.floors[0].id)
        left = Room(
            id="left", name="左室", ceiling_height_cm=280,
            vertices=[_point(x, y) for x, y in [(0, 0), (500, 0), (500, 400), (0, 400)]],
        )
        right = Room(
            id="right", name="右室", ceiling_height_cm=280,
            vertices=[_point(x, y) for x, y in [(500, 0), (800, 0), (800, 400), (500, 400)]],
        )
        wall = Wall(
            id="partition", start=_point(500, 0), end=_point(500, 400),
            thickness_cm=14, height_cm=280,
        )
        doorway = Doorway(
            id="door-1", item_type_id="builtin.doorway", name="门洞",
            wall_id="partition", room_ids=["left", "right"],
            offset_cm=100, width_cm=90, bottom_cm=0, height_cm=210,
        )
        window = Window(
            id="window-1", item_type_id="builtin.window", name="窗户",
            wall_id="partition", room_id="right",
            offset_cm=300, width_cm=100, bottom_cm=90, height_cm=120,
        )
        air_conditioner = Item(
            id="ac-1", item_type_id="builtin.air-conditioner", name="空调",
            anchor_type="wall", room_id="left", wall_id="partition",
            dimensions=Dimensions(width_cm=90, depth_cm=28, height_cm=28),
            position=WallPosition(offset_cm=230, z_cm=220),
        )
        lamp = Item(
            id="lamp-1", item_type_id="builtin.lamp", name="落地灯",
            anchor_type="floor", room_id="left",
            dimensions=Dimensions(width_cm=30, depth_cm=30, height_cm=140),
            position=FloorPosition(x_cm=100, y_cm=100, z_cm=70),
        )
        saved = self.layouts.save_floor(floor.id, SaveFloor(
            revision=floor.revision,
            home_revision=floor.home_revision,
            rooms=[left, right],
            walls=[wall],
            doorways=[doorway],
            windows=[window],
            items=[air_conditioner, lamp],
        ))
        self.assertEqual(len(saved.doorways), 1)
        self.assertEqual(saved.doorways[0].room_ids, ["left", "right"])
        self.assertEqual(saved.windows[0].room_id, "right")
        self.assertIsNone(saved.doorways[0].device_id)
        self.assertIsNone(saved.windows[0].device_id)
        self.assertIsNotNone(saved.items[0].device_id)

        reloaded = self.layouts.read().floors[0]
        self.assertEqual(reloaded.doorways[0].offset_cm, 100)
        self.assertEqual(reloaded.windows[0].room_id, "right")
        self.assertIsInstance(reloaded.items[0].position, WallPosition)
        self.assertEqual(reloaded.items[0].position.offset_cm, 230)
        self.assertIsInstance(reloaded.items[1].position, FloorPosition)
        self.assertEqual(reloaded.rooms[0].name, "左室")

        with closing(self.database.connect()) as connection:
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(connection.execute("SELECT count(*) FROM devices").fetchone()[0], 2)


class LayoutMigrationTest(unittest.TestCase):
    @staticmethod
    def _legacy_database(directory: str) -> SQLiteDatabase:
        database = SQLiteDatabase(Path(directory) / "legacy.sqlite3")
        with closing(database.connect()) as connection, connection:
            for migration in MIGRATIONS[:6]:
                connection.executescript(migration.read_text(encoding="utf-8"))
            connection.execute("""
                INSERT INTO homes(id, name, boundary_json, default_floor_height_cm)
                VALUES ('home', '原户型', '[]', 280)
            """)
        return database

    def test_backup_failure_keeps_existing_database(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = self._legacy_database(temporary)
            with patch("app.persistence.sqlite.NamedTemporaryFile", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    database.initialize()
            with closing(database.connect()) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 6)
                self.assertEqual(connection.execute("SELECT name FROM homes").fetchone()[0], "原户型")

    def test_rebuild_backs_up_existing_database_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = self._legacy_database(temporary)
            database.initialize()
            database.initialize()
            backup, = Path(temporary).glob("legacy.sqlite3.pre007-*.sqlite3")
            with closing(SQLiteDatabase(backup).connect()) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 6)
                self.assertEqual(connection.execute("SELECT name FROM homes").fetchone()[0], "原户型")
            self.assertGreaterEqual(SCHEMA_VERSION, 8)
            self.assertTrue(database.is_ready())
            with closing(database.connect()) as connection:
                self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                home_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(homes)")
                }
                item_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(items)")
                }
                item_type_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(item_types)")
                }
                self.assertIn("layout_json", home_columns)
                self.assertIn("owner_id", home_columns)
                self.assertNotIn("singleton", home_columns)
                self.assertNotIn("boundary_json", home_columns)
                self.assertIn("element_kind", item_columns)
                self.assertNotIn("floor_id", item_columns)
                self.assertIn("image_ref", item_type_columns)
                self.assertEqual(connection.execute("SELECT count(*) FROM item_types").fetchone()[0], 16)
                self.assertEqual(connection.execute("SELECT count(*) FROM device_types").fetchone()[0], 5)
                self.assertEqual(connection.execute("SELECT count(*) FROM devices").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM homes").fetchone()[0], 0)
