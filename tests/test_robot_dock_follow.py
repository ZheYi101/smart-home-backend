"""E2 布局保存后充电座跟随机器人家具移动的回归测试。"""
import asyncio
import math
from pathlib import Path
import tempfile
import unittest

from app.application.devices import ManageDevices
from app.application.layout import (
    CreateHome, Dimensions, Doorway, FloorPosition, Item, ManageLayout, Point, Room, SaveFloor, Wall,
)
from app.application.robot import ManageRobots
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.sqlite import SQLiteDatabase


def rect(x, y, width, depth):
    return [
        {"x_cm": x, "y_cm": y}, {"x_cm": x + width, "y_cm": y},
        {"x_cm": x + width, "y_cm": y + depth}, {"x_cm": x, "y_cm": y + depth},
    ]


class RobotDockFollowIntegrationTest(unittest.IsolatedAsyncioTestCase):
    """机器人家具挪动并保存布局后：充电座跟着走，停在座上的机器人一起搬，正在清扫的按新座收尾。"""

    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = SQLiteDatabase(Path(temp.name) / "robot-dock.sqlite3")
        self.database.initialize()
        scoped = self.database.for_owner("system-demo")
        layouts = SQLiteLayoutRepository(scoped)
        self.layouts = ManageLayout(layouts)
        self.devices = SQLiteDeviceRepository(scoped, layouts.item_locations)
        self.events = EventBus()
        adapter = SimulatedDeviceAdapter()
        self.adapter = adapter
        self.control = DeviceControlService(self.devices, adapter, self.events)
        temperature = TemperatureService(SQLiteEnvironmentRepository(scoped), self.devices, self.control, self.events)
        self.manage_devices = ManageDevices(
            self.devices, self.control, adapter, self.events, temperature.end_for_manual,
        )
        self.robots = ManageRobots(
            SQLiteRobotRepository(scoped), self.devices, self.layouts, self.events,
            tick_seconds=0.01, step_cm=120,
        )
        self.addAsyncCleanup(self.robots.shutdown)
        self.addAsyncCleanup(self.control.shutdown)
        home = self.layouts.create(CreateHome(name="测试住宅", width_cm=400, depth_cm=300, floor_count=1))
        self.floor_id = home.floors[0].id
        self._save_layout()

    def _save_layout(self, *, robot_x: float = 60, robot_y: float = 150) -> None:
        floor = self.layouts.floor(self.floor_id)
        walls = [
            Wall(id="north", start=Point(x_cm=0, y_cm=0), end=Point(x_cm=400, y_cm=0), thickness_cm=12, height_cm=280),
            Wall(id="south", start=Point(x_cm=0, y_cm=300), end=Point(x_cm=400, y_cm=300), thickness_cm=12, height_cm=280),
            Wall(id="west", start=Point(x_cm=0, y_cm=0), end=Point(x_cm=0, y_cm=300), thickness_cm=12, height_cm=280),
            Wall(id="east", start=Point(x_cm=400, y_cm=0), end=Point(x_cm=400, y_cm=300), thickness_cm=12, height_cm=280),
            Wall(id="mid", start=Point(x_cm=200, y_cm=0), end=Point(x_cm=200, y_cm=300), thickness_cm=12, height_cm=280),
        ]
        doorways = [Doorway(
            id="pass", name="门洞", item_type_id="builtin.doorway", wall_id="mid",
            room_ids=["left", "right"], offset_cm=150, width_cm=80, height_cm=210,
        )]
        items = [Item(
            id="robot", name="扫地机器人", item_type_id="builtin.robot-vacuum",
            anchor_type="floor", room_id="left",
            dimensions=Dimensions(width_cm=34, depth_cm=34, height_cm=9),
            position=FloorPosition(x_cm=robot_x, y_cm=robot_y, z_cm=4.5),
        )]
        self.layouts.save_floor(self.floor_id, SaveFloor(
            revision=floor.revision, home_revision=floor.home_revision,
            rooms=[
                Room(id="left", name="左室", ceiling_height_cm=280, vertices=rect(0, 0, 200, 300)),
                Room(id="right", name="右室", ceiling_height_cm=280, vertices=rect(200, 0, 200, 300)),
            ],
            walls=walls, doorways=doorways, windows=[], items=items,
        ))
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        self.adapter.set_online(self.device_id, True)

    async def _wait_for(self, predicate, timeout: float = 10.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            state = self.robots.get(self.device_id)
            if predicate(state):
                return state
            await asyncio.sleep(0.005)
        self.fail(f"等待状态超时，当前 {self.robots.get(self.device_id).status}")

    async def test_idle_robot_on_dock_moves_with_the_dock(self):
        """待机且停在充电座上的机器人：家具挪走后，充电座与机器人一起搬到新位置。"""
        before = self.robots.get(self.device_id)
        self.assertEqual((before.dock_x_cm, before.dock_y_cm), (60, 150))
        self._save_layout(robot_x=120, robot_y=60)
        self.robots.on_layout_changed(self.floor_id)
        after = self.robots.get(self.device_id)
        self.assertEqual(after.status, "idle")
        self.assertEqual((after.dock_x_cm, after.dock_y_cm), (120, 60))
        self.assertEqual((after.x_cm, after.y_cm), (120, 60))

    async def test_idle_robot_away_from_dock_keeps_position(self):
        """待机但不在座上的机器人：只有充电座挪走，机器人留在原地。"""
        stopped = self.robots.get(self.device_id)
        self.robots._cache[self.device_id] = stopped.model_copy(update={"x_cm": 100.0, "y_cm": 200.0})
        self._save_layout(robot_x=120, robot_y=60)
        self.robots.on_layout_changed(self.floor_id)
        after = self.robots.get(self.device_id)
        self.assertEqual((after.dock_x_cm, after.dock_y_cm), (120, 60))
        self.assertEqual((after.x_cm, after.y_cm), (100.0, 200.0))

    async def test_cleaning_robot_finishes_at_new_dock(self):
        """清扫中的机器人：充电座换到新位置后重规划，收尾时停在新的充电座上。"""
        started = await self.robots.command(self.device_id, "start")
        self.assertEqual(started.status, "cleaning")
        self._save_layout(robot_x=120, robot_y=60)
        self.robots.on_layout_changed(self.floor_id)
        replanned = self.robots.get(self.device_id)
        self.assertEqual((replanned.dock_x_cm, replanned.dock_y_cm), (120, 60))
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertEqual((done.dock_x_cm, done.dock_y_cm), (120, 60))
        self.assertLess(math.hypot(done.x_cm - done.dock_x_cm, done.y_cm - done.dock_y_cm), 2)

    async def test_layout_save_without_move_keeps_version(self):
        """家具停在充电座已在的位置再保存：跟座是空操作，状态版本号不变。"""
        self._save_layout(robot_x=120, robot_y=60)
        self.robots.on_layout_changed(self.floor_id)
        moved = self.robots.get(self.device_id)
        self.assertEqual((moved.dock_x_cm, moved.dock_y_cm), (120, 60))
        self._save_layout(robot_x=120, robot_y=60)
        self.robots.on_layout_changed(self.floor_id)
        after = self.robots.get(self.device_id)
        self.assertEqual((after.dock_x_cm, after.dock_y_cm), (120, 60))
        self.assertEqual(after.version, moved.version)
