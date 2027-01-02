"""场景里的扫地机器人指令动作：校验、持久化往返与执行链路。"""
import asyncio
from pathlib import Path
import tempfile
import unittest

from app.application.devices import ManageDevices
from app.application.layout import (
    CreateHome, Dimensions, Doorway, FloorPosition, Item, ManageLayout, Point, Room, SaveFloor, Wall,
)
from app.application.robot import ManageRobots
from app.application.scenes import ManageScenes
from app.application.temperature import TemperatureService
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.scenes import (
    CreateScene, RunScene, SaveScene, SceneActionInput, SceneConditions, SceneError,
)
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.robot import SQLiteRobotRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import SQLiteDatabase


def rect(x, y, width, depth):
    return [
        {"x_cm": x, "y_cm": y}, {"x_cm": x + width, "y_cm": y},
        {"x_cm": x + width, "y_cm": y + depth}, {"x_cm": x, "y_cm": y + depth},
    ]


class SceneRobotTest(unittest.IsolatedAsyncioTestCase):
    """两室户型 + 扫地机器人 + 台灯，从场景创建到运行完整链路。"""

    async def asyncSetUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = SQLiteDatabase(Path(temp.name) / "scene-robot.sqlite3")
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
        # 仿真提速：一个 tick 走 120 cm，600x450 的户型约 0.8 秒扫完，留给 200ms 延时足够裕量。
        self.robots = ManageRobots(
            SQLiteRobotRepository(scoped), self.devices, self.layouts, self.events,
            tick_seconds=0.01, step_cm=120,
        )
        self.addAsyncCleanup(self.robots.shutdown)
        self.addAsyncCleanup(self.control.shutdown)
        self.repository = SQLiteSceneRepository(scoped, layouts.item_locations)
        self.scenes = ManageScenes(self.repository, self.devices, self.control, temperature, self.events, robots=self.robots)
        home = self.layouts.create(CreateHome(name="测试住宅", width_cm=600, depth_cm=450, floor_count=1))
        self._save_layout(home.floors[0].id)

    def _save_layout(self, floor_id: str) -> None:
        floor = self.layouts.floor(floor_id)
        walls = [
            Wall(id="north", start=Point(x_cm=0, y_cm=0), end=Point(x_cm=600, y_cm=0), thickness_cm=12, height_cm=280),
            Wall(id="south", start=Point(x_cm=0, y_cm=450), end=Point(x_cm=600, y_cm=450), thickness_cm=12, height_cm=280),
            Wall(id="west", start=Point(x_cm=0, y_cm=0), end=Point(x_cm=0, y_cm=450), thickness_cm=12, height_cm=280),
            Wall(id="east", start=Point(x_cm=600, y_cm=0), end=Point(x_cm=600, y_cm=450), thickness_cm=12, height_cm=280),
            Wall(id="mid", start=Point(x_cm=300, y_cm=0), end=Point(x_cm=300, y_cm=450), thickness_cm=12, height_cm=280),
        ]
        floor = self.layouts.save_floor(floor_id, SaveFloor(
            revision=floor.revision, home_revision=floor.home_revision,
            rooms=[
                Room(id="left", name="左室", ceiling_height_cm=280, vertices=rect(0, 0, 300, 450)),
                Room(id="right", name="右室", ceiling_height_cm=280, vertices=rect(300, 0, 300, 450)),
            ],
            walls=walls,
            doorways=[Doorway(
                id="pass", name="门洞", item_type_id="builtin.doorway", wall_id="mid",
                room_ids=["left", "right"], offset_cm=185, width_cm=80, height_cm=210,
            )],
            windows=[],
            items=[
                Item(
                    id="robot", name="扫地机器人", item_type_id="builtin.robot-vacuum",
                    anchor_type="floor", room_id="left",
                    dimensions=Dimensions(width_cm=34, depth_cm=34, height_cm=9),
                    position=FloorPosition(x_cm=60, y_cm=225, z_cm=4.5),
                ),
                Item(
                    id="lamp", name="落地灯", item_type_id="builtin.lamp",
                    anchor_type="floor", room_id="left",
                    dimensions=Dimensions(width_cm=30, depth_cm=30, height_cm=140),
                    position=FloorPosition(x_cm=150, y_cm=80, z_cm=70),
                ),
            ],
        ))
        device_ids = {item.id: item.device_id for item in floor.items}
        self.robot_id = device_ids["robot"]
        self.lamp_id = device_ids["lamp"]
        assert self.robot_id and self.lamp_id
        self.adapter.set_online(self.robot_id, True)

    async def _wait_run(self, run_id: str, timeout: float = 5.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            run = self.scenes.get_run(run_id)
            if run.status not in ("pending", "running"):
                return run
            if asyncio.get_running_loop().time() > deadline:
                self.fail(f"等待场景运行结束超时，当前状态 {run.status}")
            await asyncio.sleep(0.02)

    async def test_robot_command_round_trip_and_scope_normalisation(self):
        scoped = self.scenes.create(CreateScene(name="扫左室", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="start",
                             parameters={"roomIds": ["left"]}),
        ]))
        saved = self.scenes.get(scoped.id).actions[0]
        self.assertEqual(
            (saved.action_type, saved.capability, saved.value, saved.device_id),
            ("robot_command", "start", None, self.robot_id),
        )
        self.assertEqual(saved.parameters, {"roomIds": ["left"]})

        # 不带 roomIds 的 start 表示整层清扫，归一化为空列表。
        whole = self.scenes.create(CreateScene(name="全屋清扫", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="start"),
        ]))
        self.assertEqual(self.scenes.get(whole.id).actions[0].parameters, {"roomIds": []})

        # 只有 start 携带清扫范围：pause 上的 roomIds 直接丢弃。
        paused = self.scenes.create(CreateScene(name="稍后暂停", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="pause",
                             parameters={"roomIds": ["left"]}),
        ]))
        self.assertEqual(self.scenes.get(paused.id).actions[0].parameters, {})

        for bad in ({"roomIds": "left"}, {"roomIds": [""]}, {"roomIds": [1]}, {"roomIds": {"a": 1}}):
            with self.assertRaises(SceneError) as caught:
                self.scenes.create(CreateScene(name="范围无效", enabled=True, actions=[
                    SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="start",
                                     parameters=bad),
                ]))
            self.assertEqual(caught.exception.code, "INVALID_ROBOT_SCOPE")
            self.assertIn("清扫范围无效", str(caught.exception))

        # 保存过的场景仍然原样读回，且可以直接执行。
        accepted = self.scenes.run(scoped.id, RunScene(request_id="run-scoped"))
        run = await self._wait_run(accepted.run_id)
        self.assertEqual(run.status, "succeeded")

    async def test_robot_action_validation_errors(self):
        with self.assertRaises(SceneError) as caught:
            self.scenes.create(CreateScene(name="灯当机器人", enabled=True, actions=[
                SceneActionInput(action_type="robot_command", device_id=self.lamp_id, capability="start"),
            ]))
        self.assertEqual(caught.exception.code, "ACTION_DEVICE_UNSUPPORTED")
        self.assertIn("不是扫地机器人", str(caught.exception))

        with self.assertRaises(SceneError) as caught:
            self.scenes.create(CreateScene(name="无效指令", enabled=True, actions=[
                SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="fly"),
            ]))
        self.assertEqual(caught.exception.code, "INVALID_ROBOT_ACTION")
        self.assertIn("机器人指令无效", str(caught.exception))

        # 普通设备动作不接受扫地机器人：它没有可写能力。
        with self.assertRaises(SceneError) as caught:
            self.scenes.create(CreateScene(name="机器人当开关", enabled=True, actions=[
                SceneActionInput(action_type="device_command", device_id=self.robot_id, capability="power", value=True),
            ]))
        self.assertEqual(caught.exception.code, "ACTION_DEVICE_UNSUPPORTED")
        self.assertIn("扫地机器人", str(caught.exception))

        with self.assertRaises(SceneError) as caught:
            self.scenes.create(CreateScene(name="机器人当温控", enabled=True, actions=[
                SceneActionInput(action_type="dynamic_temperature", device_id=self.robot_id),
            ]))
        self.assertEqual(caught.exception.code, "ACTION_DEVICE_UNSUPPORTED")

    async def test_start_then_pause_steps_both_succeed(self):
        scene = self.scenes.create(CreateScene(name="扫一会歇一会", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="start"),
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="pause", delay_ms=200),
        ]))
        accepted = self.scenes.run(scene.id, RunScene(request_id="run-start-pause"))
        run = await self._wait_run(accepted.run_id)
        self.assertEqual(run.status, "succeeded")
        self.assertEqual([step.status for step in run.steps], ["succeeded", "succeeded"])
        self.assertEqual([step.details["robotStatus"] for step in run.steps], ["cleaning", "paused"])
        self.assertIn("coveragePercent", run.steps[0].details)
        self.assertIn("totalCells", run.steps[0].details)
        self.assertEqual(self.robots.get(self.robot_id).status, "paused")

    async def test_start_step_is_idempotent_while_robot_is_cleaning(self):
        """机器人还在一个没结束的任务里（这里用暂停保证状态稳定）时再执行「开始清扫」：步骤成功但不重新开始。"""
        await self.robots.command(self.robot_id, "start")
        for _ in range(100):
            if self.robots.get(self.robot_id).covered_cells > 0:
                break
            await asyncio.sleep(0.01)
        paused = await self.robots.command(self.robot_id, "pause")
        self.assertEqual(paused.status, "paused")
        scene = self.scenes.create(CreateScene(name="再扫一次", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="start"),
        ]))
        accepted = self.scenes.run(scene.id, RunScene(request_id="run-start-again"))
        run = await self._wait_run(accepted.run_id)
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(run.steps[0].details.get("note"), "already-running")
        self.assertIn("未重复开始", run.steps[0].details.get("message", ""))
        after = self.robots.get(self.robot_id)
        self.assertEqual((after.status, after.started_at, after.covered_cells), (paused.status, paused.started_at, paused.covered_cells))
        self.assertEqual(after.scope, paused.scope)

    async def test_dock_step_returns_to_charge(self):
        scene = self.scenes.create(CreateScene(name="回充电座", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="dock"),
        ]))
        accepted = self.scenes.run(scene.id, RunScene(request_id="run-dock"))
        run = await self._wait_run(accepted.run_id)
        self.assertEqual(run.status, "succeeded")
        self.assertEqual(run.steps[0].status, "succeeded")
        self.assertIn(run.steps[0].details["robotStatus"], ("returning", "charging"))
        # 电量满时充电一个 tick 就转入待机，所以终点是「已回充」的充电或待机状态。
        for _ in range(100):
            if self.robots.get(self.robot_id).status in ("charging", "idle"):
                break
            await asyncio.sleep(0.02)
        self.assertIn(self.robots.get(self.robot_id).status, ("charging", "idle"))
        self.assertEqual(
            (self.robots.get(self.robot_id).x_cm, self.robots.get(self.robot_id).y_cm),
            (self.robots.get(self.robot_id).dock_x_cm, self.robots.get(self.robot_id).dock_y_cm),
        )

    async def test_start_step_fails_when_robot_offline(self):
        self.manage_devices.set_online(self.robot_id, False)
        scene = self.scenes.create(CreateScene(
            name="离线清扫", enabled=True,
            conditions=SceneConditions(require_any_device_online=False),
            actions=[SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="start")],
        ))
        accepted = self.scenes.run(scene.id, RunScene(request_id="run-offline"))
        run = await self._wait_run(accepted.run_id)
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.steps[0].status, "failed")
        self.assertEqual(run.steps[0].details["code"], "ROBOT_OFFLINE")
        self.assertIn("机器人离线", run.steps[0].reason)

    async def test_resume_step_fails_when_robot_not_paused(self):
        scene = self.scenes.create(CreateScene(name="直接继续", enabled=True, actions=[
            SceneActionInput(action_type="robot_command", device_id=self.robot_id, capability="resume"),
        ]))
        accepted = self.scenes.run(scene.id, RunScene(request_id="run-resume-idle"))
        run = await self._wait_run(accepted.run_id)
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.steps[0].status, "failed")
        self.assertEqual(run.steps[0].details["code"], "ROBOT_NOT_PAUSED")
        self.assertIn("机器人当前不在暂停状态", run.steps[0].reason)
