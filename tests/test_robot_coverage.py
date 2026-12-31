"""E2 覆盖路径规划、绕行与不可达反馈的回归测试。"""
import asyncio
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
from app.domain.devices import CommandRequest, DeviceError
from app.domain.robot import RobotError
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.sqlite import SQLiteDatabase
from app.policy.robot import build_grid, heading_between, plan_coverage, plan_dock


def rect(x, y, width, depth):
    return [
        {"x_cm": x, "y_cm": y}, {"x_cm": x + width, "y_cm": y},
        {"x_cm": x + width, "y_cm": y + depth}, {"x_cm": x, "y_cm": y + depth},
    ]


def two_room_layout(*, with_doorway=True, blocking_item=None):
    layout = {
        "boundary": rect(0, 0, 400, 300),
        "rooms": [
            {"id": "left", "vertices": rect(0, 0, 200, 300)},
            {"id": "right", "vertices": rect(200, 0, 200, 300)},
        ],
        "walls": [
            {"id": "north", "start": {"x_cm": 0, "y_cm": 0}, "end": {"x_cm": 400, "y_cm": 0}, "thickness_cm": 12},
            {"id": "south", "start": {"x_cm": 0, "y_cm": 300}, "end": {"x_cm": 400, "y_cm": 300}, "thickness_cm": 12},
            {"id": "west", "start": {"x_cm": 0, "y_cm": 0}, "end": {"x_cm": 0, "y_cm": 300}, "thickness_cm": 12},
            {"id": "east", "start": {"x_cm": 400, "y_cm": 0}, "end": {"x_cm": 400, "y_cm": 300}, "thickness_cm": 12},
            {"id": "mid", "start": {"x_cm": 200, "y_cm": 0}, "end": {"x_cm": 200, "y_cm": 300}, "thickness_cm": 12},
        ],
        "doorways": [],
        "items": [],
    }
    if with_doorway:
        layout["doorways"].append({
            "id": "pass", "wall_id": "mid", "room_ids": ["left", "right"],
            "offset_cm": 150, "width_cm": 80, "bottom_cm": 0, "height_cm": 210,
        })
    if blocking_item is not None:
        layout["items"].append(blocking_item)
    return layout


class RobotCoveragePolicy(unittest.TestCase):
    def test_boustrophedon_with_astar_crosses_doorway_and_avoids_furniture(self):
        obstacle = {
            "id": "table", "anchor_type": "floor", "position": {"x_cm": 310, "y_cm": 120, "z_cm": 30},
            "dimensions": {"width_cm": 80, "depth_cm": 60, "height_cm": 60}, "rotation_deg": 0,
        }
        grid = build_grid(two_room_layout(blocking_item=obstacle), start=(60, 150))
        plan = plan_coverage(grid, (60, 150))
        self.assertTrue(plan.reachable)
        self.assertEqual(plan.unreachable_cells, 0)
        self.assertGreater(len(plan.path), 50)
        self.assertAlmostEqual(plan.coverage_percent, 100.0)
        # 路径相邻点必须来自相邻栅格（A* 绕行，而非随机跳点）。
        for prev, current in zip(plan.path, plan.path[1:]):
            self.assertLessEqual(abs(prev.x_cm - current.x_cm) + abs(prev.y_cm - current.y_cm), grid.cell_cm * 1.01)
        # 家具占位及内缩范围不得成为可通行格。
        blocked = grid.nearest_free(310, 120)
        self.assertNotEqual(blocked, (int((310 - grid.origin_x_cm) // grid.cell_cm),
                                      int((120 - grid.origin_y_cm) // grid.cell_cm)))
        self.assertTrue(any(point.x_cm > 220 for point in plan.path))

    def test_blocked_passage_reports_unreachable_cells(self):
        grid = build_grid(two_room_layout(with_doorway=False), start=(60, 150))
        plan = plan_coverage(grid, (60, 150))
        self.assertFalse(plan.reachable)
        self.assertGreater(plan.unreachable_cells, 20)
        self.assertIn("不可达", plan.message)
        self.assertTrue(all(point.x_cm < 190 for point in plan.path))

    def test_robot_own_footprint_is_excluded_from_obstacles(self):
        robot = {
            "id": "self-robot", "anchor_type": "floor", "position": {"x_cm": 60, "y_cm": 150, "z_cm": 4.5},
            "dimensions": {"width_cm": 34, "depth_cm": 34, "height_cm": 9}, "rotation_deg": 0,
        }
        layout = two_room_layout(blocking_item=robot)
        blocked_start = build_grid(layout, start=(62.5, 162.5))
        self.assertNotIn((2, 6), blocked_start.free)
        ignored_start = build_grid(layout, start=(62.5, 162.5), ignore_item_ids={"self-robot"})
        self.assertIn((2, 6), ignored_start.free)
        self.assertGreater(len(ignored_start.free), len(blocked_start.free))

    def test_dock_route_and_heading(self):
        grid = build_grid(two_room_layout(), start=(60, 150))
        route = plan_dock(grid, grid.nearest_free(330, 240), grid.dock)
        self.assertTrue(route)
        self.assertEqual(route[-1], grid.dock)
        self.assertEqual(heading_between((0, 0), (10, 0)), 0)
        self.assertEqual(heading_between((0, 0), (0, 10)), 90)


class RobotServiceIntegrationTest(unittest.IsolatedAsyncioTestCase):
    """从布局、设备绑定到实时事件检查 E2 完整链路。"""

    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = SQLiteDatabase(Path(temp.name) / "robot.sqlite3")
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
        self._save_layout(with_doorway=True)

    def _save_layout(self, *, with_doorway: bool) -> None:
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
        )] if with_doorway else []
        items = [Item(
            id="robot", name="扫地机器人", item_type_id="builtin.robot-vacuum",
            anchor_type="floor", room_id="left",
            dimensions=Dimensions(width_cm=34, depth_cm=34, height_cm=9),
            position=FloorPosition(x_cm=60, y_cm=150, z_cm=4.5),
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

    async def test_start_pause_resume_dock_and_layout_change(self):
        listing = self.robots.list().items
        self.assertEqual(len(listing), 1)
        plan = self.robots.plan(self.device_id)
        self.assertTrue(plan.reachable)
        self.assertGreater(len(plan.path), 20)

        queue = self.events.subscribe()
        state = await self.robots.command(self.device_id, "start")
        self.assertEqual(state.status, "cleaning")
        await asyncio.sleep(0.08)
        moving = self.robots.get(self.device_id)
        self.assertNotEqual((moving.x_cm, moving.y_cm), (state.x_cm, state.y_cm))
        self.assertTrue(any(message["type"] == "robot.state" for message in queue._queue))
        self.events.unsubscribe(queue)

        paused = await self.robots.command(self.device_id, "pause")
        self.assertEqual(paused.status, "paused")
        await asyncio.sleep(0.05)
        self.assertEqual((self.robots.get(self.device_id).x_cm, self.robots.get(self.device_id).y_cm),
                         (paused.x_cm, paused.y_cm))
        resumed = await self.robots.command(self.device_id, "resume")
        self.assertEqual(resumed.status, "cleaning")

        self._save_layout(with_doorway=False)
        self.robots.on_layout_changed(self.floor_id)
        replanned = self.robots.get(self.device_id)
        self.assertIn("不可达", replanned.message)
        self.assertTrue(all(point.x_cm < 190 for point in replanned.path))

        docking = await self.robots.command(self.device_id, "dock")
        self.assertEqual(docking.status, "returning")
        await asyncio.sleep(0.35)
        self.assertIn(self.robots.get(self.device_id).status, ("charging", "idle", "returning"))

    async def test_offline_robot_rejects_start(self):
        self.manage_devices.set_online(self.device_id, False)
        with self.assertRaises(RobotError) as caught:
            await self.robots.command(self.device_id, "start")
        self.assertEqual(caught.exception.code, "ROBOT_OFFLINE")

    async def test_dock_reports_unreachable_when_charger_is_blocked(self):
        await self.robots.command(self.device_id, "start")
        for _ in range(60):
            if self.robots.get(self.device_id).x_cm > 230:
                break
            await asyncio.sleep(0.01)
        self.assertGreater(self.robots.get(self.device_id).x_cm, 230)
        self._save_layout(with_doorway=False)
        self.robots.on_layout_changed(self.floor_id)
        state = await self.robots.command(self.device_id, "dock")
        self.assertEqual(state.status, "unreachable")
        self.assertEqual(state.path, [])
        self.assertIn("充电座", state.message)
        await asyncio.sleep(0.05)
        self.assertEqual(self.robots.get(self.device_id).status, "unreachable")

    async def test_resume_restores_returning_status(self):
        await self.robots.command(self.device_id, "start")
        await self.robots.command(self.device_id, "pause")
        self.assertEqual((await self.robots.command(self.device_id, "resume")).status, "cleaning")
        self.assertEqual((await self.robots.command(self.device_id, "dock")).status, "returning")
        await self.robots.command(self.device_id, "pause")
        self.assertEqual((await self.robots.command(self.device_id, "resume")).status, "returning")

    async def test_archived_device_stops_simulation_safely(self):
        await self.robots.command(self.device_id, "start")
        floor = self.layouts.floor(self.floor_id)
        self.layouts.save_floor(floor.id, SaveFloor(
            revision=floor.revision, home_revision=floor.home_revision,
            rooms=[Room(id="left", name="左室", ceiling_height_cm=280, vertices=rect(0, 0, 200, 300)),
                   Room(id="right", name="右室", ceiling_height_cm=280, vertices=rect(200, 0, 200, 300))],
            walls=floor.walls, doorways=floor.doorways, windows=[], items=[],
        ))
        self.robots.on_home_changed()
        await asyncio.sleep(0.05)
        self.assertNotIn(self.device_id, self.robots._cache)
        self.assertEqual(self.robots.list().items, [])

    async def test_restart_resumes_cleaning_task(self):
        started = await self.robots.command(self.device_id, "start")
        await asyncio.sleep(0.05)
        paused_at = self.robots.get(self.device_id)
        self.assertNotEqual((paused_at.x_cm, paused_at.y_cm), (started.x_cm, started.y_cm))
        await self.robots.shutdown()

        reopened = ManageRobots(
            SQLiteRobotRepository(self.database.for_owner("system-demo")),
            self.devices, self.layouts, self.events, tick_seconds=0.01, step_cm=120,
        )
        try:
            reopened.restore_tasks()
            resumed = reopened.get(self.device_id)
            for _ in range(50):
                if (resumed.x_cm, resumed.y_cm) != (paused_at.x_cm, paused_at.y_cm):
                    break
                await asyncio.sleep(0.01)
                resumed = reopened.get(self.device_id)
            self.assertEqual(resumed.status, "cleaning")
            self.assertNotEqual((resumed.x_cm, resumed.y_cm), (paused_at.x_cm, paused_at.y_cm))
        finally:
            await reopened.shutdown()

    async def test_robot_capabilities_are_read_only_for_generic_control(self):
        """设备面板和场景只能看到机器人状态，启停统一走机器人命令接口。"""
        self.assertFalse(self.devices.capability(self.device_id, "power")["writable"])
        with self.assertRaises(DeviceError) as caught:
            await self.control.submit(
                self.device_id,
                CommandRequest(request_id="generic-power", capability="power", value=False),
                source="manual",
            )
        self.assertEqual(caught.exception.code, "CAPABILITY_READ_ONLY")
        # 机器人服务自己的状态同步不受只读能力限制。
        state = await self.robots.command(self.device_id, "start")
        self.assertEqual(state.status, "cleaning")
        snapshot = self.devices.get(self.device_id)
        self.assertEqual(snapshot.values["status"], "cleaning")
        self.assertIs(snapshot.values["power"], True)
