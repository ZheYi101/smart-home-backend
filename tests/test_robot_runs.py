"""E2 清扫记录的回归测试：任务收尾各落一条历史，列表按时间倒序、不因重启重复。"""
import asyncio
from pathlib import Path
import tempfile
import unittest

from app.api.robot import clamp_run_limit
from app.application.devices import ManageDevices
from app.application.layout import (
    CreateHome, Dimensions, Doorway, FloorPosition, Item, ManageLayout, Point, Room, SaveFloor, Wall,
)
from app.application.robot import ManageRobots
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.robot import RobotError, RobotScope
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.robot_runs import SQLiteRobotRunRepository
from app.persistence.sqlite import SQLiteDatabase


def rect(x, y, width, depth):
    return [
        {"x_cm": x, "y_cm": y}, {"x_cm": x + width, "y_cm": y},
        {"x_cm": x + width, "y_cm": y + depth}, {"x_cm": x, "y_cm": y + depth},
    ]


class RobotRunsTest(unittest.IsolatedAsyncioTestCase):
    """从布局、设备绑定到清扫收尾，检查清扫记录的落库与查询。"""

    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = SQLiteDatabase(Path(temp.name) / "robot-runs.sqlite3")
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
            runs=SQLiteRobotRunRepository(scoped), tick_seconds=0.01, step_cm=120,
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

    async def _wait_for(self, predicate, timeout: float = 10.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            state = self.robots.get(self.device_id)
            if predicate(state):
                return state
            await asyncio.sleep(0.005)
        self.fail(f"等待状态超时，当前 {self.robots.get(self.device_id).status}")

    def test_run_limit_is_clamped_to_sane_range(self):
        self.assertEqual(clamp_run_limit(0), 1)
        self.assertEqual(clamp_run_limit(-5), 1)
        self.assertEqual(clamp_run_limit(20), 20)
        self.assertEqual(clamp_run_limit(999), 50)

    async def test_completed_task_writes_one_record_per_task(self):
        """整层扫完写一条 completed 记录（覆盖数 == 目标数）；第二个任务再追加一条，范围随记录保存。"""
        whole = self.robots.plan(self.device_id)
        first = await self.robots.command(self.device_id, "start")
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        records = self.robots.runs(self.device_id).items
        self.assertEqual(len(records), 1)
        run = records[0]
        self.assertEqual(run.device_id, self.device_id)
        self.assertEqual(run.floor_id, self.floor_id)
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.covered_cells, whole.target_cells)
        self.assertEqual(run.total_cells, whole.target_cells)
        self.assertEqual(run.unreachable_cells, 0)
        self.assertIsNone(run.scope)
        self.assertEqual(run.cell_cm, whole.cell_cm)
        self.assertEqual(run.started_at, first.started_at)
        self.assertTrue(run.message.startswith("清扫完成"), run.message)
        self.assertGreaterEqual(run.finished_at, run.started_at)
        self.assertGreater(run.duration_seconds, 0)

        # 第二个任务按房间清扫：范围进记录，新的在前。
        second = await self.robots.command(self.device_id, "start", RobotScope(room_ids=["left"]))
        self.assertEqual(second.status, "cleaning")
        await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        records = self.robots.runs(self.device_id).items
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].started_at, second.started_at)
        self.assertEqual(records[0].scope.room_ids, ["left"])
        self.assertEqual(records[0].covered_cells, second.total_cells)
        self.assertEqual(records[1].started_at, first.started_at)
        self.assertIsNone(records[1].scope)

    async def test_manual_stop_writes_stopped_record(self):
        """用户叫停是一次收尾：写一条 stopped，被拒的启动与空闲时的空停不产生记录。"""
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        await self.robots.command(self.device_id, "stop")
        records = self.robots.runs(self.device_id).items
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].status, "stopped")
        self.assertEqual(records[0].message, "已停止清扫")
        self.assertGreater(records[0].covered_cells, 0)
        self.assertGreater(records[0].duration_seconds, 0)

        # 已空闲时再停不算任务收尾；低电量被拒的启动也从未运行，都不写记录。
        await self.robots.command(self.device_id, "stop")
        self.robots._cache[self.device_id] = self.robots.get(self.device_id).model_copy(
            update={"battery_percent": 14.9})
        with self.assertRaises(RobotError) as caught:
            await self.robots.command(self.device_id, "start")
        self.assertEqual(caught.exception.code, "BATTERY_LOW")
        self.assertEqual(len(self.robots.runs(self.device_id).items), 1)

    async def test_blocked_finish_writes_partial_record(self):
        """智能门关着扫不完全屋：就地不可达收尾，记录 status=partial 且带不可达格数。"""
        self._save_layout(with_doorway=True, smart_door=True)
        self.device_id = self.layouts.floor(self.floor_id).items[0].device_id
        self.adapter.set_online(self.device_id, True)
        plan = self.robots.plan(self.device_id)
        self.assertGreater(plan.unreachable_cells, 0)
        await self.robots.command(self.device_id, "start")
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "unreachable")
        records = self.robots.runs(self.device_id).items
        self.assertEqual(len(records), 1)
        run = records[0]
        self.assertEqual(run.status, "partial")
        self.assertGreater(run.unreachable_cells, 0)
        # target_cells 只数走得到的目标格，不可达格单列在 unreachable_cells 里；可达的全部扫到了。
        self.assertEqual(run.covered_cells, run.total_cells)
        self.assertEqual(run.total_cells, plan.target_cells)
        self.assertIn("卧室门未开", run.message)

    async def test_list_is_newest_first_and_honours_limit(self):
        """两次任务两条记录：默认最新的在前；limit=1 只取最新一条。"""
        first = await self.robots.command(self.device_id, "start", RobotScope(room_ids=["left"]))
        await self._wait_for(lambda s: s.status in ("idle", "unreachable") and s.started_at is None)
        second = await self.robots.command(self.device_id, "start", RobotScope(room_ids=["right"]))
        self.assertEqual(second.status, "cleaning")
        await self._wait_for(lambda s: s.status in ("idle", "unreachable") and s.started_at is None)

        records = self.robots.runs(self.device_id).items
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].started_at, second.started_at)
        self.assertEqual(records[0].scope.room_ids, ["right"])
        self.assertEqual(records[1].started_at, first.started_at)
        self.assertEqual(records[1].scope.room_ids, ["left"])
        latest = self.robots.runs(self.device_id, 1).items
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0].id, records[0].id)

    async def test_restart_does_not_duplicate_records(self):
        """清扫中重启：任务恢复继续跑，收尾时仍然只有一条记录。"""
        started = await self.robots.command(self.device_id, "start")
        await asyncio.sleep(0.05)
        paused_at = self.robots.get(self.device_id)
        self.assertNotEqual((paused_at.x_cm, paused_at.y_cm), (started.x_cm, started.y_cm))
        await self.robots.shutdown()

        reopened = ManageRobots(
            SQLiteRobotRepository(self.database.for_owner("system-demo")),
            self.devices, self.layouts, self.events,
            runs=SQLiteRobotRunRepository(self.database.for_owner("system-demo")),
            tick_seconds=0.01, step_cm=120,
        )
        try:
            reopened.restore_tasks()
            resumed = reopened.get(self.device_id)
            self.assertEqual(resumed.status, "cleaning")
            await reopened.command(self.device_id, "stop")
            records = reopened.runs(self.device_id).items
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].status, "stopped")
            self.assertEqual(records[0].started_at, started.started_at)
        finally:
            await reopened.shutdown()

    async def test_commands_that_cut_a_task_short_record_it_once(self):
        """没扫完就重新开始、或手动回充：被顶掉的那次各记一条「已停止」；之后充电途中叫停不再重记。"""
        # 空闲时回充没有顶掉任何任务：不记。
        await self.robots.command(self.device_id, "dock")
        self.assertEqual(self.robots.runs(self.device_id).items, [])
        await self._wait_for(lambda s: s.status == "idle")

        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        restarted = await self.robots.command(self.device_id, "start", RobotScope(room_ids=["left"]))
        await self._wait_for(lambda s: s.covered_cells > 0 and s.started_at == restarted.started_at)
        # 电量调低：回座后要充一会儿，充电阶段才观察得到。
        self.robots._cache[self.device_id] = self.robots.get(self.device_id).model_copy(update={"battery_percent": 40.0})
        await self.robots.command(self.device_id, "dock")
        records = self.robots.runs(self.device_id).items
        self.assertEqual([run.status for run in records], ["stopped", "stopped"])
        self.assertEqual(records[0].message, "已手动回充，清扫未完成")
        self.assertEqual(records[1].message, "已重新开始清扫，上一次清扫提前结束")
        self.assertGreater(records[1].covered_cells, 0)
        self.assertEqual(records[1].scope, None)

        # 回充、充电途中再叫停：同一次任务不会多出第三条。
        charging = await self._wait_for(lambda s: s.status == "charging")
        self.assertLess(charging.battery_percent, 100.0)
        await self.robots.command(self.device_id, "stop")
        self.assertEqual(len(self.robots.runs(self.device_id).items), 2)

    async def test_rejected_restart_leaves_the_running_task_alone(self):
        """范围里没有地面时「开始」被拒：正在进行的清扫原样继续，也不会多出一条记录。"""
        started = await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        with self.assertRaises(RobotError) as caught:
            await self.robots.command(self.device_id, "start", RobotScope(room_ids=["nowhere"]))
        self.assertEqual(caught.exception.code, "ROBOT_SCOPE_EMPTY")
        before = self.robots.get(self.device_id)
        await asyncio.sleep(0.1)
        after = self.robots.get(self.device_id)
        self.assertEqual((after.status, after.started_at), ("cleaning", started.started_at))
        self.assertGreater(after.covered_cells, before.covered_cells)
        self.assertEqual(self.robots.runs(self.device_id).items, [])

    async def test_layout_change_with_nothing_left_finishes_the_task(self):
        """布局变化时剩余目标格已经没了：按扫完收尾（记历史、回座），不会停在「清扫中」却没有路。"""
        await self.robots.command(self.device_id, "start")
        await self._wait_for(lambda s: s.covered_cells > 0)
        self.robots._remaining_cells = lambda state, grid: set()
        self.robots.on_layout_changed(self.floor_id)
        state = self.robots.get(self.device_id)
        self.assertIn(state.status, ("returning", "charging"))
        records = self.robots.runs(self.device_id).items
        self.assertEqual([run.status for run in records], ["completed"])
        self.assertTrue(records[0].message.startswith("布局已变化，剩余区域已没有可清扫的地面；清扫完成"), records[0].message)
        done = await self._wait_for(lambda s: s.status in ("idle", "unreachable"))
        self.assertEqual(done.status, "idle")
        self.assertIn("剩余区域已没有可清扫的地面", done.message)
        self.assertEqual(len(self.robots.runs(self.device_id).items), 1)
