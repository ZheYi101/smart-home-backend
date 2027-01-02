"""E2 覆盖路径规划、绕行与不可达反馈的回归测试。"""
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
from app.domain.devices import CommandRequest, DeviceError
from app.domain.robot import RobotError, RobotScope, RobotZone
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.sqlite import SQLiteDatabase
from app.policy.robot import (
    GridMap, a_star, build_grid, cells_in_rooms, cells_in_zone, heading_between, plan_coverage, plan_dock,
    reachable_cells,
)


def rect(x, y, width, depth):
    return [
        {"x_cm": x, "y_cm": y}, {"x_cm": x + width, "y_cm": y},
        {"x_cm": x + width, "y_cm": y + depth}, {"x_cm": x, "y_cm": y + depth},
    ]


def starter_layout():
    """与前端参考户型等价的三室户型（camelCase，顺带覆盖后端对两种键名的兼容）。"""
    def box(x, y, w, d):
        return [{"xCm": x, "yCm": y}, {"xCm": x + w, "yCm": y}, {"xCm": x + w, "yCm": y + d}, {"xCm": x, "yCm": y + d}]

    def furniture(id_, room, w, d, x, y, rot=0):
        return {"id": id_, "anchorType": "floor", "roomId": room, "rotationDeg": rot,
                "dimensions": {"widthCm": w, "depthCm": d, "heightCm": 75}, "position": {"xCm": x, "yCm": y}}

    def wall(id_, x1, y1, x2, y2):
        return {"id": id_, "start": {"xCm": x1, "yCm": y1}, "end": {"xCm": x2, "yCm": y2}, "thicknessCm": 12}

    return {
        "rooms": [
            {"id": "living", "vertices": box(0, 0, 540, 740)},
            {"id": "bedroom", "vertices": box(540, 0, 400, 370)},
            {"id": "study", "vertices": box(540, 370, 400, 370)},
        ],
        "walls": [wall("north", 0, 0, 940, 0), wall("east", 940, 0, 940, 740), wall("south", 0, 740, 940, 740),
                  wall("west", 0, 0, 0, 740), wall("hall", 540, 0, 540, 740), wall("partition", 540, 370, 940, 370)],
        "doorways": [
            {"wall_id": "hall", "bottom_cm": 0, "offset_cm": 260, "width_cm": 90},
            {"wall_id": "hall", "bottom_cm": 0, "offset_cm": 594, "width_cm": 90},
        ],
        "items": [
            furniture("sofa", "living", 160, 80, 240, 94), furniture("seat", "living", 160, 80, 82, 236, 90),
            furniture("dining", "living", 140, 80, 274, 506), furniture("bed", "bedroom", 160, 200, 762, 134),
            furniture("desk", "study", 140, 80, 758, 486), furniture("robot", "living", 34, 34, 110, 640),
        ],
    }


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
        # 路径相邻点必须来自相邻栅格（含对角，A* 绕行而非随机跳点）。
        for prev, current in zip(plan.path, plan.path[1:]):
            step = math.hypot(prev.x_cm - current.x_cm, prev.y_cm - current.y_cm)
            self.assertLessEqual(step, grid.cell_cm * 1.42)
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

    def test_closed_door_is_a_wall_and_open_door_passes(self):
        """关着的门按墙体处理：与没有门洞完全等价；开着的门和没有设备的普通门洞照常通行。"""
        layout = two_room_layout()
        layout["doorways"][0]["id"] = "smart-pass"
        layout["doorways"][0]["device_id"] = "door-device-1"
        open_grid = build_grid(layout, start=(60, 150))
        self.assertTrue(plan_coverage(open_grid, (60, 150)).reachable)
        closed_grid = build_grid(layout, start=(60, 150), closed_opening_ids={"smart-pass"})
        no_door_grid = build_grid(two_room_layout(with_doorway=False), start=(60, 150))
        self.assertEqual(closed_grid.free, no_door_grid.free)
        closed_plan = plan_coverage(closed_grid, (60, 150))
        self.assertFalse(closed_plan.reachable)
        self.assertGreater(closed_plan.unreachable_cells, 20)
        self.assertTrue(all(point.x_cm < 190 for point in closed_plan.path))
        # 关的是别的门洞 id 时不受影响。
        self.assertEqual(build_grid(layout, start=(60, 150), closed_opening_ids={"other"}).free, open_grid.free)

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

    def test_astar_moves_diagonally_without_cutting_corners(self):
        """八邻域 A*：开阔处走斜线更短；斜行不切角，擦着障碍拐弯时两侧直行格都必须可通行。"""
        free = {(col, row) for col in range(8) for row in range(8)}
        open_grid = GridMap("floor", 25, 0, 0, 8, 8, free)
        straight = a_star(open_grid, (0, 0), (5, 5))
        self.assertEqual(straight[0], (0, 0))
        self.assertEqual(straight[-1], (5, 5))
        # 5 步斜行直达，而不是 10 步直行。
        self.assertEqual(len(straight), 6)
        for before, after in zip(straight, straight[1:]):
            self.assertEqual((abs(after[0] - before[0]), abs(after[1] - before[1])), (1, 1))

        # 只在一个角上相接的两格不算连通：机身过不去零宽的缝，连通性仍与四邻域一致。
        pinched = GridMap("floor", 25, 0, 0, 8, 8, free - {(1, 0), (0, 1)})
        self.assertNotIn((1, 1), reachable_cells(pinched, (0, 0)))
        self.assertEqual(a_star(pinched, (0, 0), (1, 1), reachable_cells(pinched, (0, 0))), [])

        # 绕开 (1, 1) 这块障碍时不能从 (2, 1) 斜切到 (1, 2)。
        around = GridMap("floor", 25, 0, 0, 8, 8, free - {(1, 1)})
        route = a_star(around, (2, 0), (0, 2), reachable_cells(around, (2, 0)))
        self.assertEqual((route[0], route[-1]), ((2, 0), (0, 2)))
        for before, after in zip(route, route[1:]):
            if {before, after} == {(2, 1), (1, 2)}:
                self.fail(f"斜行切过了障碍角：{route}")

    def test_nearest_run_order_cuts_transit_on_reference_floor(self):
        """参考户型上按最近段访问：每格至少首次到达一次，总路径压进单次电量预算。"""
        layout = starter_layout()
        grid = build_grid(layout, start=(110, 640), ignore_item_ids={"robot"})
        plan = plan_coverage(grid, (110, 640))
        self.assertTrue(plan.reachable)
        self.assertEqual(plan.target_cells, plan.free_cells)
        self.assertEqual(len(plan.marks), len(plan.path))
        # 首次到达的格数等于可通行格数，说明没有漏扫；其余点都是过渡。
        self.assertEqual(sum(plan.marks), plan.free_cells)
        # 按真实步长累加（斜行 √2 格）。旧实现按行号访问时为 501 m；四邻域 A* 时 226.5 m，电量预算约 283 m。
        length_cm = sum(
            math.hypot(b.x_cm - a.x_cm, b.y_cm - a.y_cm) for a, b in zip(plan.path, plan.path[1:])
        )
        self.assertLessEqual(length_cm, 22000)
        self.assertEqual(plan.coverage_percent, 100.0)

    def test_room_first_walkable_order_cuts_repeated_passing(self):
        """房间扫完再换房间、按可走距离挑最近段：转场不再踏进未扫区域，也没有跑出去再折回来补窄条的长转场。

        旧实现按直线距离挑段：床边窄条的端点比书房的段远，机器人先去书房，最后再走 32 步回来补；
        途经未扫格 20 个、重复经过 111 次。现在分别为个位数和 100 以内。
        """
        layout = starter_layout()
        grid = build_grid(layout, start=(110, 640), ignore_item_ids={"robot"})
        plan = plan_coverage(grid, (110, 640))
        cells = [grid.cell_of(point) for point in plan.path]
        visits: dict[tuple[int, int], int] = {}
        for cell in cells:
            visits[cell] = visits.get(cell, 0) + 1
        self.assertEqual(sum(plan.marks), plan.free_cells)
        # 重复经过 = 路径点数减去去重后的格数。
        self.assertLessEqual(len(cells) - len(visits), 100)
        # 同一格最多被经过 4 次（门洞附近来回)，不会更多。
        self.assertLessEqual(max(visits.values()), 4)
        self.assertEqual(grid.room_of[(4, 20)], "living")
        self.assertEqual(grid.room_of[(24, 5)], "bedroom")

    def test_layout_keys_accept_camel_case_and_snake_case(self):
        """用例层 dump 出的是 snake_case，前端原样 JSON 是 camelCase，两种键名要得到同一张栅格。"""
        keys = {"xCm": "x_cm", "yCm": "y_cm", "anchorType": "anchor_type", "rotationDeg": "rotation_deg",
                "bottomCm": "bottom_cm", "offsetCm": "offset_cm", "widthCm": "width_cm", "depthCm": "depth_cm",
                "heightCm": "height_cm", "wallId": "wall_id", "thicknessCm": "thickness_cm"}

        def snake(value):
            if isinstance(value, list):
                return [snake(item) for item in value]
            if isinstance(value, dict):
                return {keys.get(key, key): snake(item) for key, item in value.items()}
            return value

        layout = starter_layout()
        camel = build_grid(layout, start=(110, 640), ignore_item_ids={"robot"})
        snake_grid = build_grid(snake(layout), start=(110, 640), ignore_item_ids={"robot"})
        self.assertTrue(camel.free)
        self.assertEqual(camel.free, snake_grid.free)

    def test_targets_limit_coverage_to_rooms_or_zone(self):
        layout = starter_layout()
        grid = build_grid(layout, start=(110, 640), ignore_item_ids={"robot"})
        bedroom = cells_in_rooms(grid, layout["rooms"], ["bedroom"])
        self.assertGreater(len(bedroom), 50)
        for cell in bedroom:
            x, y = grid.center(cell)
            self.assertTrue(540 <= x <= 940 and 0 <= y <= 370)
        plan = plan_coverage(grid, (110, 640), bedroom)
        self.assertEqual(plan.target_cells, len(bedroom))
        self.assertEqual(sum(plan.marks), len(bedroom))
        for point, mark in zip(plan.path, plan.marks):
            if mark:
                self.assertTrue(540 <= point.x_cm <= 940 and 0 <= point.y_cm <= 370)
        zone = cells_in_zone(grid, RobotZone(x_cm=200, y_cm=400, width_cm=300, depth_cm=300))
        self.assertTrue(zone)
        for cell in zone:
            x, y = grid.center(cell)
            self.assertTrue(200 <= x <= 500 and 400 <= y <= 700)
        zoned = plan_coverage(grid, (110, 640), zone)
        self.assertEqual(zoned.target_cells, len(zone))
        self.assertEqual(zoned.coverage_percent, 100.0)
        self.assertEqual(sum(zoned.marks), len(zone))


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

    def _save_layout(self, *, with_doorway: bool, smart_door: bool = False) -> None:
        floor = self.layouts.floor(self.floor_id)
        walls = [
            Wall(id="north", start=Point(x_cm=0, y_cm=0), end=Point(x_cm=400, y_cm=0), thickness_cm=12, height_cm=280),
            Wall(id="south", start=Point(x_cm=0, y_cm=300), end=Point(x_cm=400, y_cm=300), thickness_cm=12, height_cm=280),
            Wall(id="west", start=Point(x_cm=0, y_cm=0), end=Point(x_cm=0, y_cm=300), thickness_cm=12, height_cm=280),
            Wall(id="east", start=Point(x_cm=400, y_cm=0), end=Point(x_cm=400, y_cm=300), thickness_cm=12, height_cm=280),
            Wall(id="mid", start=Point(x_cm=200, y_cm=0), end=Point(x_cm=200, y_cm=300), thickness_cm=12, height_cm=280),
        ]
        doorways = [Doorway(
            id="pass", name="卧室门" if smart_door else "门洞",
            item_type_id="builtin.smart-door" if smart_door else "builtin.doorway", wall_id="mid",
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
        # 等到位置开始变化即可；步长大于栅格时一个 tick 能走很远，固定睡眠会把机器人送进右室。
        moving = await self._wait_for(lambda s: (s.x_cm, s.y_cm) != (state.x_cm, state.y_cm))
        self.assertTrue(any(message["type"] == "robot.state" for message in queue._queue))
        self.events.unsubscribe(queue)

        paused = await self.robots.command(self.device_id, "pause")
        self.assertEqual(paused.status, "paused")
        await asyncio.sleep(0.05)
        self.assertEqual((self.robots.get(self.device_id).x_cm, self.robots.get(self.device_id).y_cm),
                         (paused.x_cm, paused.y_cm))
        resumed = await self.robots.command(self.device_id, "resume")
        self.assertEqual(resumed.status, "cleaning")

        # 封堵门洞时机器人仍在左室：重规划只能覆盖左室剩余目标格，右室计入不可达。
        self.assertLess(self.robots.get(self.device_id).x_cm, 190)
        self._save_layout(with_doorway=False)
        self.robots.on_layout_changed(self.floor_id)
        replanned = self.robots.get(self.device_id)
        self.assertIn("不可达", replanned.message)
        self.assertTrue(replanned.message.startswith("布局已变化"))
        self.assertGreater(replanned.unreachable_cells, 0)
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

    # ---- 以下覆盖路径排序、覆盖口径、续扫、增量事件与清扫范围 ----

    def _set_battery(self, percent: float) -> None:
        self.robots._cache[self.device_id] = self.robots.get(self.device_id).model_copy(update={"battery_percent": percent})

    async def _wait_for(self, predicate, timeout: float = 10.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            state = self.robots.get(self.device_id)
            if predicate(state):
                return state
            await asyncio.sleep(0.005)
        self.fail(f"等待状态超时，当前 {self.robots.get(self.device_id).status}")

    async def test_advance_consumes_several_points_per_tick(self):
        """步长 120 cm 大于栅格 25 cm 时，一个 tick 应连续消化多个路径点，而不是原地空转。"""
        started = await self.robots.command(self.device_id, "start")
        moved, appended = self.robots._advance(started)
        consumed = len(started.path) - len(moved.path)
        self.assertGreaterEqual(consumed, 2)
        distance = math.hypot(moved.x_cm - started.x_cm, moved.y_cm - started.y_cm)
        self.assertLessEqual(distance, self.robots._step_cm + 0.01)
        self.assertLess(moved.battery_percent, started.battery_percent)
        # 途中拐弯的路径点也进轨迹：相邻轨迹点沿路径的一段（直行或 45° 斜行），在顶点处拐弯而不是切角。
        self.assertGreaterEqual(len(appended), 1)
        self.assertLessEqual(len(appended), consumed + 1)
        vertices = [(point.x_cm, point.y_cm) for point in started.path[:consumed]] + [(moved.x_cm, moved.y_cm)]
        for point in appended:
            self.assertTrue(any(math.isclose(point.x_cm, vx, abs_tol=0.06) and math.isclose(point.y_cm, vy, abs_tol=0.06)
                                for vx, vy in vertices), (point, vertices))
        for before, after in zip(appended, appended[1:]):
            dx, dy = abs(after.x_cm - before.x_cm), abs(after.y_cm - before.y_cm)
            self.assertTrue(math.isclose(dx, dy, abs_tol=0.06) or dx < 0.06 or dy < 0.06, (before, after))

    async def test_start_clears_trail_and_rejects_low_battery(self):
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: len(s.trail) > 0)
        await self.robots.command(self.device_id, "stop")
        restarted = await self.robots.command(self.device_id, "start")
        self.assertEqual(restarted.trail, [])
        self.assertEqual(restarted.covered_cells, 0)
        await self.robots.command(self.device_id, "stop")
        self._set_battery(14.9)
        with self.assertRaises(RobotError) as caught:
            await self.robots.command(self.device_id, "start")
        self.assertEqual(caught.exception.code, "BATTERY_LOW")
        self.assertEqual(caught.exception.status, 409)

    async def test_coverage_counts_unique_cells_until_last_target(self):
        """覆盖率只随首次到达的目标格增长，最后一个目标格之前不会提前显示 100%。"""
        plan = self.robots.plan(self.device_id)
        self.assertGreater(len(plan.path), plan.target_cells)  # 路径里确实有过渡点
        await self.robots.command(self.device_id, "start")
        seen_full = False
        while True:
            state = await self._wait_for(lambda s: s.status != "cleaning" or s.coverage_percent >= 100.0)
            if state.status != "cleaning":
                break
            seen_full = True
            self.assertFalse(any(state.marks), "还有未覆盖目标格时覆盖率不应到 100%")
            self.assertEqual(state.covered_cells, state.total_cells)
            await asyncio.sleep(0.01)
        self.assertTrue(seen_full)
        # 覆盖率到 100% 之后先回充电座再充电，任务在充满后才结束。
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertEqual(done.coverage_percent, 100.0)
        self.assertEqual(done.covered_cells, plan.target_cells)
        self.assertTrue(done.message.startswith("清扫完成"))

    async def test_low_battery_returns_then_resumes_from_breakpoint(self):
        """低电回充后自动回到断点续扫，直到全部目标格覆盖完成。"""
        plan = self.robots.plan(self.device_id)
        self._set_battery(15.005)
        started = await self.robots.command(self.device_id, "start")
        self.assertEqual(started.status, "cleaning")
        returning = await self._wait_for(lambda s: s.status == "returning")
        self.assertIn("充满后将继续清扫", returning.message)
        self.assertTrue(returning.resume_path)
        charging = await self._wait_for(lambda s: s.status == "charging")
        self.assertAlmostEqual((charging.x_cm, charging.y_cm), (charging.dock_x_cm, charging.dock_y_cm), places=2)
        # 在座期间的持续消息与抵座消息同一说法：充电就是充电，不叫「回充」。
        ticking = await self._wait_for(lambda s: s.status == "charging" and not s.message.startswith("已回充"))
        self.assertEqual(ticking.message, "正在充电，充满后将继续清扫")
        resumed = await self._wait_for(lambda s: s.status == "cleaning")
        self.assertIn("从断点继续清扫", resumed.message)
        self.assertEqual(resumed.resume_path, [])
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertEqual(done.coverage_percent, 100.0)
        self.assertEqual(done.covered_cells, plan.target_cells)
        self.assertGreaterEqual(done.battery_percent, 15.0)
        # 续扫完成后没有待续任务，再充满也只是待机。
        self.assertEqual(done.resume_path, [])
        # 收尾消息要用规划摘要，不能把「已回充，从断点继续清扫」这类过程消息当成清扫结果。
        self.assertTrue(done.message.startswith("清扫完成：" + plan.message), done.message)
        self.assertNotIn("断点", done.message)

    async def test_completion_after_resume_keeps_plan_summary_and_unreachable(self):
        """暂停后继续再跑完：收尾消息取规划摘要；重规划出的不可达格不会因为过程消息而丢失。"""
        plan = self.robots.plan(self.device_id)
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        await self.robots.command(self.device_id, "pause")
        resumed = await self.robots.command(self.device_id, "resume")
        self.assertEqual(resumed.message, "已继续执行")
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual((done.status, done.coverage_percent), ("idle", 100.0))
        self.assertTrue(done.message.startswith("清扫完成：" + plan.message), done.message)

        # 第二轮：清扫中封堵门洞后暂停再继续，跑完仍要落到不可达状态并保留不可达提示
        # （机器人此刻在哪一间都一样：另一间的剩余目标格都算不可达）。
        self._set_battery(100)
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        self._save_layout(with_doorway=False)
        self.robots.on_layout_changed(self.floor_id)
        replanned = self.robots.get(self.device_id)
        self.assertGreater(replanned.unreachable_cells, 0)
        await self.robots.command(self.device_id, "pause")
        await self.robots.command(self.device_id, "resume")
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "unreachable")
        self.assertIn("不可达", done.message)
        self.assertFalse(done.message.startswith("清扫完成"), done.message)

    async def test_finished_task_returns_to_dock_and_charges(self):
        """扫完自动回充电座并充满，下一段路径从充电座出发；划区、按房间清扫一样，手动停止则留在原地。"""
        await self.robots.command(self.device_id, "start")
        returning = await self._wait_for(lambda s: s.status == "returning")
        self.assertIn("正在返回充电座", returning.message)
        self.assertEqual((returning.resume_path, returning.pending_status), ([], "idle"))
        charging = await self._wait_for(lambda s: s.status == "charging")
        self.assertAlmostEqual((charging.x_cm, charging.y_cm), (charging.dock_x_cm, charging.dock_y_cm), places=2)
        # 抵座那一刻是「已返回充电座，正在充电」，下一个 tick 起就是普通的「正在充电」。
        self.assertIn("正在充电", charging.message)
        self.assertNotIn("充满后将继续清扫", charging.message)
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual((done.status, done.battery_percent), ("idle", 100.0))
        self.assertEqual((done.pending_status, done.pending_result), ("", ""))
        self.assertTrue(done.message.startswith("清扫完成："), done.message)
        self.assertAlmostEqual((done.x_cm, done.y_cm), (done.dock_x_cm, done.dock_y_cm), places=2)

        # 划区在右室：扫完照样回左室的充电座，再从充电座出发去扫。
        zone = RobotScope(zone=RobotZone(x_cm=200, y_cm=0, width_cm=200, depth_cm=300))
        zoned = await self.robots.command(self.device_id, "start", zone)
        self.assertEqual(zoned.status, "cleaning")
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertEqual(done.covered_cells, self.robots.plan(self.device_id, zone).target_cells)
        self.assertAlmostEqual((done.x_cm, done.y_cm), (done.dock_x_cm, done.dock_y_cm), places=2)

        # 手动停止是用户叫停：留在原地，不自动回去。
        await self.robots.command(self.device_id, "start", zone)
        await self._wait_for(lambda s: s.x_cm > 210)
        stopped = await self.robots.command(self.device_id, "stop")
        self.assertEqual((stopped.status, stopped.pending_status), ("idle", ""))
        self.assertGreater(stopped.x_cm, 210)
        await asyncio.sleep(0.05)
        self.assertEqual(self.robots.get(self.device_id).status, "idle")

    async def test_return_blocked_by_closed_door_keeps_result(self):
        """在门的另一侧扫完、门关着回不去：就地收尾，消息既保留清扫结果，也点名门。"""
        self._save_layout(with_doorway=True, smart_door=True)
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        door_id = next(doorway.device_id for doorway in self.layouts.floor(self.floor_id).doorways)
        self.adapter.set_online(self.device_id, True)
        self.devices.apply_state(door_id, {"open": True})
        zone = RobotScope(zone=RobotZone(x_cm=200, y_cm=0, width_cm=200, depth_cm=300))
        expected = self.robots.plan(self.device_id, zone).target_cells
        await self.robots.command(self.device_id, "start", zone)
        await self._wait_for(lambda s: s.x_cm > 210)
        closed = self.devices.apply_state(door_id, {"open": False})
        self.events.publish("device.state", closed.model_dump(by_alias=True))
        # 门一关，划区里落在门洞上的几格变成墙体，重规划后扫不到；以重规划后的目标数为准。
        replanned = await self._wait_for(lambda s: "门状态已变化" in s.message)
        self.assertLess(replanned.total_cells, expected)
        self.assertGreaterEqual(replanned.total_cells, expected - 4)
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertEqual(done.covered_cells, replanned.total_cells)
        self.assertTrue(done.message.startswith("清扫完成："), done.message)
        self.assertIn("卧室门未开", done.message)
        self.assertIn("充电座不可达", done.message)
        self.assertEqual(done.closed_doors, ["卧室门"])
        self.assertGreater(done.x_cm, 210)
        self.assertEqual((done.pending_status, done.pending_result), ("", ""))

    async def test_task_return_survives_restart(self):
        """扫完回座的路上重启：恢复后继续回座、充满，仍以清扫完成的消息收尾。"""
        await self.robots.command(self.device_id, "start")
        returning = await self._wait_for(lambda s: s.status == "returning" and s.pending_status)
        await self.robots.shutdown()
        reopened = ManageRobots(
            SQLiteRobotRepository(self.database.for_owner("system-demo")),
            self.devices, self.layouts, self.events, tick_seconds=0.01, step_cm=120,
        )
        try:
            reopened.restore_tasks()
            resumed = reopened.get(self.device_id)
            self.assertEqual(resumed.status, "returning")
            self.assertEqual(resumed.pending_status, "idle")
            deadline = asyncio.get_running_loop().time() + 10
            while asyncio.get_running_loop().time() < deadline and reopened.get(self.device_id).status in ("returning", "charging"):
                await asyncio.sleep(0.01)
            done = reopened.get(self.device_id)
            self.assertEqual((done.status, done.battery_percent), ("idle", 100.0))
            self.assertTrue(done.message.startswith("清扫完成："), done.message)
        finally:
            await reopened.shutdown()

    async def test_commands_use_latest_pose_not_stale_snapshot(self):
        """tick 之间不落库，命令必须基于内存里的最新位姿，而不是上一次持久化的旧快照。"""
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.battery_percent < 99.5)
        stopped = await self.robots.command(self.device_id, "stop")
        self.assertLess(stopped.battery_percent, 99.5)

    async def test_manual_dock_and_stop_clear_pending_resume(self):
        self._set_battery(15.005)
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.status == "returning")
        stopped = await self.robots.command(self.device_id, "stop")
        self.assertEqual(stopped.status, "idle")
        self.assertEqual(stopped.resume_path, [])

    async def test_state_carries_cell_size_start_time_and_eta(self):
        """cellCm 随规划写入；startedAt 任务期间有值、暂停与续扫不变、收尾清空；etaSeconds 行进时递减，暂停为空，充电按差多少电量估算。"""
        started = await self.robots.command(self.device_id, "start")
        self.assertEqual(started.cell_cm, self.robots.plan(self.device_id).cell_cm)
        self.assertTrue(started.started_at)
        self.assertGreater(started.eta_seconds or 0, 0)
        await self._wait_for(lambda s: s.covered_cells > 20)
        mid = self.robots.get(self.device_id)
        self.assertEqual(mid.started_at, started.started_at)
        self.assertLess(mid.eta_seconds, started.eta_seconds)
        paused = await self.robots.command(self.device_id, "pause")
        self.assertIsNone(paused.eta_seconds)
        self.assertEqual(paused.started_at, started.started_at)
        resumed = await self.robots.command(self.device_id, "resume")
        self.assertEqual(resumed.started_at, started.started_at)
        self.assertGreater(resumed.eta_seconds or 0, 0)
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual((done.started_at, done.eta_seconds), (None, None))
        self.assertEqual(done.cell_cm, started.cell_cm)

        # 扫完回座已经充满；要观察充电时长，先把电量放掉再手动回充。
        self.assertEqual(done.battery_percent, 100.0)
        self._set_battery(50)
        await self.robots.command(self.device_id, "dock")
        returning = await self._wait_for(lambda s: s.status == "returning")
        self.assertTrue(returning.started_at and returning.eta_seconds)
        charging = await self._wait_for(lambda s: s.status == "charging")
        expected = (100 - charging.battery_percent) / 2 * self.robots._tick_seconds
        self.assertAlmostEqual(charging.eta_seconds or -1, expected, places=3)
        idle = await self._wait_for(lambda s: s.status == "idle")
        self.assertEqual((idle.started_at, idle.eta_seconds), (None, None))

    async def test_tick_events_are_incremental_and_persist_less_often(self):
        queue = self.events.subscribe()
        try:
            await self.robots.command(self.device_id, "start")
            await asyncio.sleep(0.3)
            events = [message["data"] for message in list(queue._queue) if message["type"] == "robot.state"]
        finally:
            self.events.unsubscribe(queue)
        self.assertGreater(len(events), 5)
        full = [event for event in events if "path" in event]
        delta = [event for event in events if "path" not in event]
        self.assertGreater(len(delta), len(full))
        self.assertTrue(all("trailAppend" in event for event in delta))
        self.assertTrue(all("trail" not in event for event in delta))
        # 每 tick 都广播，但只有迁移和每 8 个 tick 才落库，版本号增长远慢于事件数。
        self.assertLess(self.robots.get(self.device_id).version, len(events))
        persisted = SQLiteRobotRepository(self.database.for_owner("system-demo")).get(self.device_id)
        self.assertEqual(persisted.status, "cleaning")
        self.assertTrue(persisted.marks)

    async def test_paused_direction_survives_restart(self):
        await self.robots.command(self.device_id, "start")
        await self.robots.command(self.device_id, "dock")
        paused = await self.robots.command(self.device_id, "pause")
        self.assertEqual(paused.status, "paused")
        await self.robots.shutdown()
        reopened = ManageRobots(
            SQLiteRobotRepository(self.database.for_owner("system-demo")),
            self.devices, self.layouts, self.events, tick_seconds=0.01, step_cm=120,
        )
        try:
            reopened.restore_tasks()
            self.assertEqual(reopened.get(self.device_id).status, "paused")
            # 任务开始时刻随快照持久化：重启后「已运行」时长不会归零。
            self.assertEqual(reopened.get(self.device_id).started_at, paused.started_at)
            resumed = await reopened.command(self.device_id, "resume")
            self.assertEqual(resumed.status, "returning")
        finally:
            await reopened.shutdown()

    async def test_scope_limits_plan_and_start(self):
        left = self.robots.plan(self.device_id, RobotScope(room_ids=["left"]))
        self.assertEqual(left.scope.room_ids, ["left"])
        whole = self.robots.plan(self.device_id)
        self.assertLess(left.target_cells, whole.target_cells)
        self.assertTrue(all(point.x_cm < 200 for point, mark in zip(left.path, left.marks) if mark))
        started = await self.robots.command(self.device_id, "start", RobotScope(room_ids=["left"]))
        self.assertEqual(started.status, "cleaning")
        self.assertEqual(started.scope.room_ids, ["left"])
        self.assertEqual(started.total_cells, left.target_cells)
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertEqual(done.covered_cells, left.target_cells)
        await self.robots.command(self.device_id, "stop")
        zone = self.robots.plan(self.device_id, RobotScope(zone=RobotZone(x_cm=200, y_cm=0, width_cm=200, depth_cm=300)))
        self.assertGreater(zone.target_cells, 20)
        self.assertTrue(all(200 <= point.x_cm <= 400 for point, mark in zip(zone.path, zone.marks) if mark))
        with self.assertRaises(RobotError) as caught:
            self.robots.plan(self.device_id, RobotScope(zone=RobotZone(x_cm=0, y_cm=0, width_cm=5, depth_cm=5)))
        self.assertEqual(caught.exception.code, "ROBOT_SCOPE_EMPTY")
        with self.assertRaises(RobotError) as caught:
            self.robots.plan(self.device_id, RobotScope(room_ids=["no-such-room"]))
        self.assertEqual(caught.exception.code, "ROBOT_SCOPE_EMPTY")

    async def test_closed_smart_door_blocks_passage_until_reopened(self):
        """智能门默认关着：门后不可达、消息点名门；收尾落在不可达。开门后重新开始，右室可达。"""
        self._save_layout(with_doorway=True, smart_door=True)
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        door_id = next(doorway.device_id for doorway in self.layouts.floor(self.floor_id).doorways)
        self.adapter.set_online(self.device_id, True)
        self.assertFalse(self.devices.get(door_id).values["open"], "智能门默认关闭")
        plan = self.robots.plan(self.device_id)
        self.assertEqual(plan.closed_doors, ["卧室门"])
        self.assertFalse(plan.reachable)
        self.assertGreater(plan.unreachable_cells, 20)
        self.assertIn("卧室门未开", plan.message)
        self.assertTrue(all(point.x_cm < 190 for point in plan.path))

        started = await self.robots.command(self.device_id, "start")
        self.assertEqual(started.status, "cleaning")
        self.assertIn("卧室门未开", started.message)
        running = await self._wait_for(lambda s: len(s.trail) > 10)
        self.assertTrue(all(point.x_cm < 190 for point in running.trail))
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "unreachable")
        self.assertIn("卧室门未开", done.message)
        # 收尾后轨迹清空，地图上不再留着线。
        self.assertEqual(done.trail, [])
        self.assertLess(done.x_cm, 190)

        # 用户开门后重新开始：右室可达，不再提示关门。
        opened = self.devices.apply_state(door_id, {"open": True})
        self.events.publish("device.state", opened.model_dump(by_alias=True))
        await asyncio.sleep(0.05)
        reopened = self.robots.plan(self.device_id)
        self.assertEqual(reopened.closed_doors, [])
        self.assertTrue(reopened.reachable)
        self.assertNotIn("未开", reopened.message)
        self.assertTrue(any(point.x_cm > 210 for point in reopened.path))

    async def test_closing_door_mid_clean_replans_to_remaining_side(self):
        """清扫中关门：进行中的任务收到门事件后重规划，剩余目标只剩门的这一侧，另一侧划为不可达。"""
        self._save_layout(with_doorway=True, smart_door=True)
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        door_id = next(doorway.device_id for doorway in self.layouts.floor(self.floor_id).doorways)
        self.adapter.set_online(self.device_id, True)
        self.devices.apply_state(door_id, {"open": True})
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        self.assertLess(self.robots.get(self.device_id).x_cm, 190, "关门前机器人应仍在左室")
        closed = self.devices.apply_state(door_id, {"open": False})
        self.events.publish("device.state", closed.model_dump(by_alias=True))
        blocked = await self._wait_for(lambda s: "门状态已变化" in s.message)
        self.assertGreater(blocked.unreachable_cells, 0)
        self.assertTrue(all(point.x_cm < 190 for point in blocked.path))
        # 轨迹只属于进行中的任务：收尾前记下它，收尾后被清空。
        running = await self._wait_for(lambda s: len(s.trail) > 10)
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "unreachable")
        self.assertTrue(all(point.x_cm < 190 for point in running.trail), "机器人不应穿过关着的门")
        self.assertLess(done.x_cm, 190)
        self.assertEqual(done.trail, [])

    async def test_closing_door_with_nothing_left_on_this_side_names_the_door(self):
        """这一侧没有要扫的、只剩门另一侧时关门：没有可达的剩余目标，重规划与收尾仍要点名门。"""
        self._save_layout(with_doorway=True, smart_door=True)
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        door_id = next(doorway.device_id for doorway in self.layouts.floor(self.floor_id).doorways)
        self.adapter.set_online(self.device_id, True)
        self.devices.apply_state(door_id, {"open": True})
        # 只扫右室：机器人还在左室（没有要扫的目标）时关门，右室的剩余目标全部被门挡住。
        await self.robots.command(self.device_id, "start", RobotScope(room_ids=["right"]))
        self.assertLess(self.robots.get(self.device_id).x_cm, 190)
        closed = self.devices.apply_state(door_id, {"open": False})
        self.events.publish("device.state", closed.model_dump(by_alias=True))
        blocked = await self._wait_for(lambda s: "门状态已变化" in s.message)
        self.assertIn("卧室门未开", blocked.message)
        self.assertEqual(blocked.closed_doors, ["卧室门"])
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "unreachable")
        self.assertIn("卧室门未开", done.message)
        self.assertEqual(done.closed_doors, ["卧室门"])
        # 重规划后的剩余路径不越过门：关门后机器人不再进入右室。
        self.assertTrue(all(point.x_cm < 190 for point in blocked.path))

    async def test_dock_through_closed_door_names_the_door(self):
        """机器人在门的另一侧而门关着：手动回充与低电回充都不可达，提示点名门而不是「家具封堵」。"""
        self._save_layout(with_doorway=True, smart_door=True)
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        door_id = next(doorway.device_id for doorway in self.layouts.floor(self.floor_id).doorways)
        self.adapter.set_online(self.device_id, True)
        # 开着门扫右室，机器人过门后再关门。
        self.devices.apply_state(door_id, {"open": True})
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.x_cm > 210)
        closed = self.devices.apply_state(door_id, {"open": False})
        self.events.publish("device.state", closed.model_dump(by_alias=True))
        docked = await self.robots.command(self.device_id, "dock")
        self.assertEqual(docked.status, "unreachable")
        self.assertIn("卧室门未开", docked.message)
        self.assertEqual(docked.closed_doors, ["卧室门"])

    async def test_plain_doorway_ignores_open_state(self):
        """普通门洞没有设备：即使布局里有其它设备，也照常通行，不受关门影响。"""
        plan = self.robots.plan(self.device_id)
        self.assertEqual(plan.closed_doors, [])
        self.assertTrue(plan.reachable)

    async def test_suction_command_sets_level_and_persists(self):
        """切换吸力档位：状态与消息按档位更新、不改变任务状态，且档位随快照落库。"""
        state = await self.robots.command(self.device_id, "suction", suction="strong")
        self.assertEqual(state.suction, "strong")
        self.assertIn("强力", state.message)
        self.assertEqual(state.status, "idle")
        persisted = SQLiteRobotRepository(self.database.for_owner("system-demo")).get(self.device_id)
        self.assertEqual(persisted.suction, "strong")

    async def test_suction_command_requires_level(self):
        """不带档位的 suction 命令被拒绝：提示指定档位，状态码 422。"""
        with self.assertRaises(RobotError) as caught:
            await self.robots.command(self.device_id, "suction")
        self.assertEqual(caught.exception.code, "SUCTION_REQUIRED")
        self.assertEqual(caught.exception.status, 422)

    async def test_suction_level_scales_motion_and_battery(self):
        """同一状态推进一个 tick：档位越强走得越远、耗电越快。"""
        started = await self.robots.command(self.device_id, "start")
        moved = {}
        for level in ("quiet", "standard", "strong"):
            advanced, _ = self.robots._advance(started.model_copy(update={"suction": level}))
            moved[level] = (
                math.hypot(advanced.x_cm - started.x_cm, advanced.y_cm - started.y_cm),
                started.battery_percent - advanced.battery_percent,
            )
        self.assertLess(moved["quiet"][0], moved["standard"][0])
        self.assertLess(moved["standard"][0], moved["strong"][0])
        self.assertLess(moved["quiet"][1], moved["standard"][1])
        self.assertLess(moved["standard"][1], moved["strong"][1])

    async def test_suction_change_keeps_task_running(self):
        """清扫中切档：任务不被打断、路径不重排，下一次推进按新档位变慢，后台仿真继续跑。"""
        started = await self.robots.command(self.device_id, "start")
        self.assertEqual(started.status, "cleaning")
        standard_moved, _ = self.robots._advance(started)
        changed = await self.robots.command(self.device_id, "suction", suction="quiet")
        self.assertEqual(changed.status, "cleaning")
        self.assertEqual(changed.suction, "quiet")
        self.assertEqual(len(changed.path), len(started.path))
        quiet_moved, _ = self.robots._advance(changed)
        self.assertLess(
            math.hypot(quiet_moved.x_cm - changed.x_cm, quiet_moved.y_cm - changed.y_cm),
            math.hypot(standard_moved.x_cm - started.x_cm, standard_moved.y_cm - started.y_cm),
        )
        # 切档没有停掉任务：后台仿真继续推进，位置随之变化。
        await self._wait_for(lambda s: (s.x_cm, s.y_cm) != (changed.x_cm, changed.y_cm))
