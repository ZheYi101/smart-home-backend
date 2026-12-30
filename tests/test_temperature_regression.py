import asyncio
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from app.application.adaptive import AdaptiveScene
from app.application.environment import ManageEnvironment
from app.domain.environment import InjectEnvironment, RoomAutomation
from app.workspaces import Workspace
from app.application.devices import ManageDevices
from app.application.layout import (
    CreateHome,
    Dimensions,
    Item,
    ManageLayout,
    Point,
    Room,
    SaveFloor,
    Wall,
    WallPosition,
)
from app.application.temperature import TemperatureService, TemperatureSkip
from app.control.events import EventBus
from app.control.service import DeviceControlService
from app.devices.simulator import SimulatedDeviceAdapter
from app.domain.devices import CommandRequest, utc_now
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.sqlite import SQLiteDatabase


class TemperatureSessionRegressionTest(unittest.IsolatedAsyncioTestCase):
    """验证自动温控与手动接管的确认状态。"""

    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        path = Path(self._temporary.name) / "smart-home-test.sqlite3"
        self.database = SQLiteDatabase(path)
        self.database.initialize()
        self._seed()

        layout_repository = SQLiteLayoutRepository(self.database)
        self.environment = SQLiteEnvironmentRepository(self.database)
        self.devices = SQLiteDeviceRepository(self.database, layout_repository.item_locations)
        self.events = EventBus()
        self.adapter = SimulatedDeviceAdapter()
        self.control = DeviceControlService(self.devices, self.adapter, self.events)
        self.temperature = TemperatureService(
            self.environment, self.devices, self.control, self.events,
        )
        self.manual = ManageDevices(
            self.devices, self.control, self.adapter, self.events, self.temperature.end_for_manual,
        )
        self.addAsyncCleanup(self.control.shutdown)

    def _seed(self) -> None:
        layouts = ManageLayout(SQLiteLayoutRepository(self.database))
        home = layouts.create(CreateHome(name="测试房屋", width_cm=800, depth_cm=600, floor_count=1))
        floor = layouts.floor(home.floors[0].id)
        room = Room(
            id="room-test",
            name="客厅",
            room_type="living",
            floor_offset_cm=0,
            ceiling_height_cm=280,
            vertices=[
                Point(x_cm=x, y_cm=y) for x, y in [(0, 0), (800, 0), (800, 600), (0, 600)]
            ],
        )
        wall = Wall(
            id="wall-test",
            start=Point(x_cm=0, y_cm=0),
            end=Point(x_cm=800, y_cm=0),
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
                    id="item-test",
                    item_type_id="builtin.air-conditioner",
                    name="空调",
                    anchor_type="wall",
                    room_id="room-test",
                    wall_id="wall-test",
                    dimensions=Dimensions(width_cm=90, depth_cm=28, height_cm=28),
                    position=WallPosition(offset_cm=300, z_cm=220),
                ),
            ],
        ))
        self.device_id = floor.items[0].device_id
        assert self.device_id is not None
        with closing(self.database.connect()) as connection, connection:
            connection.execute("""
                UPDATE devices SET state_json = json_set(state_json, '$.targetTemperature', 24)
                WHERE id = ?
            """, (self.device_id,))
            connection.execute("""
                INSERT INTO scene_runs
                    (id, scene_id, request_id, actor_id, status, version,
                     config_snapshot_json, context_json, created_at)
                VALUES ('run-test', 'scene-home', 'request-test', 'system-demo',
                        'succeeded', 0, '{}', '{}', ?)
            """, (utc_now(),))

    async def test_recheck_turn_on_applies_session_target(self) -> None:
        self.environment.add_sample("room-test", 25.5, 36.0, 75.0, "summer", "test")
        device = self.devices.get(self.device_id)
        self.assertIsNotNone(device)

        details = await self.temperature.start(
            device,
            "room-test",
            "run-test",
            {"coolTargetC": 26, "heatTargetC": 20, "freshnessMinutes": 30},
        )
        self.assertEqual(details["targetC"], 26.0)
        snapshot = self.devices.get(self.device_id)
        self.assertIsNotNone(snapshot)
        self.assertFalse(snapshot.values["power"])
        self.assertEqual(snapshot.values["targetTemperature"], 24)

        session = self.environment.active_session_for_device(self.device_id)
        self.assertIsNotNone(session)
        self.assertEqual(session.target_c, 26.0)

        self.environment.add_sample("room-test", 28.0, 36.0, 75.0, "summer", "test")
        await self.temperature.recheck_room("room-test")

        snapshot = self.devices.get(self.device_id)
        self.assertIsNotNone(snapshot)
        self.assertTrue(snapshot.values["power"])
        self.assertEqual(snapshot.values["mode"], "cool")
        self.assertAlmostEqual(float(snapshot.values["targetTemperature"]), 26.0)

        session = self.environment.active_session_for_device(self.device_id)
        self.assertIsNotNone(session)
        self.assertIsNotNone(session.last_decision)
        self.assertEqual(session.last_decision["action"], "turn_on")

    def _pause_device_command(self, capability: str, value: object) -> tuple[asyncio.Event, asyncio.Event]:
        entered = asyncio.Event()
        release = asyncio.Event()
        execute = self.adapter.execute

        async def pause(device, key, command_value):
            if key == capability and command_value == value:
                entered.set()
                await release.wait()
            return await execute(device, key, command_value)

        self.adapter.execute = pause
        return entered, release

    async def _start_cooling(self, indoor: float) -> dict[str, object]:
        self.environment.add_sample("room-test", indoor, 36, 75, "summer", "test")
        return await self.temperature.start(
            self.manual.snapshot(self.device_id), "room-test", "run-test",
            {"coolTargetC": 26, "heatTargetC": 20, "freshnessMinutes": 30},
        )

    async def _manual_off(self, request_id: str):
        return await self.manual.submit(self.device_id, CommandRequest(
            request_id=request_id, capability="power", value=False,
        ))

    async def _wait_manual_success(self, request_id: str) -> None:
        async with asyncio.timeout(5):
            while True:
                record = self.manual.command(self.device_id, request_id)
                if record.status in {"succeeded", "failed", "timed_out"}:
                    self.assertEqual(record.status, "succeeded")
                    return
                await asyncio.sleep(.01)

    def move_ac(self) -> None:
        layouts = ManageLayout(SQLiteLayoutRepository(self.database))
        floor = layouts.read().floors[0]
        first = floor.rooms[0].model_copy(update={"vertices": [
            Point(x_cm=x, y_cm=y) for x, y in [(0, 0), (400, 0), (400, 600), (0, 600)]
        ]})
        second = first.model_copy(update={
            "id": "room-b", "name": "乙室",
            "vertices": [Point(x_cm=p.x_cm + 400, y_cm=p.y_cm) for p in first.vertices],
        })
        ac = floor.items[0].model_copy(update={
            "room_id": second.id, "position": WallPosition(offset_cm=600, z_cm=220),
        })
        layouts.save_floor(floor.id, SaveFloor(
            revision=floor.revision, home_revision=layouts.read().revision,
            rooms=[first, second], walls=floor.walls, items=[ac],
        ))

    def _humid_sample(self):
        return self.environment.add_sample(
            "room-test", 28, 33, 80, "summer", "simulation", illuminance_lux=60, occupied=True,
        )

    async def _manager(self):
        scene = AdaptiveScene(self.environment, self.devices, self.control)
        manager = ManageEnvironment(self.environment, self.temperature, self.events, scene, self.devices)
        self.addAsyncCleanup(manager.shutdown)
        self.control.on_manual_success = manager.manual_confirmed
        await manager.configure("room-test", RoomAutomation(enabled=True, manual_minutes=1), "system-demo")
        return manager

    @staticmethod
    def _sample(humidity=80, occupied=True):
        return InjectEnvironment(room_id="room-test", indoor_temperature=30, outdoor_temperature=35,
                                 humidity_percent=humidity, illuminance_lux=100, occupied=occupied,
                                 season="summer")

    async def test_high_humidity_yields_to_cooling_but_vacancy_ends_it(self):
        manager = await self._manager()
        await self._start_cooling(30)
        humid = await manager.inject(self._sample())
        self.assertEqual(humid.last_run.results[0].outcome, "temperature")
        self.assertEqual(self.devices.get(self.device_id).values["mode"], "cool")
        vacant = await manager.inject(self._sample(90, False))
        self.assertIn("无人", vacant.decisions[0])
        self.assertEqual(self.temperature.sessions(), [])
        self.assertFalse(self.devices.get(self.device_id).values["power"])
        with self.assertRaisesRegex(TemperatureSkip, "无人"):
            await self.temperature.start(self.devices.get(self.device_id), "room-test", "run-test", None)

    async def test_vacancy_cancels_inflight_thermostat_start(self):
        manager = await self._manager()
        entered, release = self._pause_device_command("power", True)
        task = asyncio.create_task(self._start_cooling(32))
        await asyncio.wait_for(entered.wait(), 3)
        try:
            await manager.inject(self._sample(85, False))
        finally:
            release.set()
        with self.assertRaises(TemperatureSkip):
            await task
        self.assertFalse(self.devices.get(self.device_id).values["power"])
        self.assertFalse(self.temperature.sessions())

    async def test_dry_hysteresis_and_stale_reading_after_settings_change(self):
        manager = await self._manager()
        for humidity, power in [(70, True), (69, True), (66, True), (65, False), (69, False)]:
            await manager.inject(self._sample(humidity))
            self.assertEqual(self.devices.get(self.device_id).values["power"], power)
        with closing(self.database.connect()) as db, db:
            db.execute("UPDATE environment_samples SET observed_at='2020-01-01T01:00:00.000Z'")
        changed = await manager.configure(
            "room-test", RoomAutomation(version=1, enabled=True, dry_at_percent=55), "system-demo",
        )
        self.assertTrue(changed.stale)
        self.assertIn("等待新读数", changed.decisions[0])
        self.assertFalse(self.devices.get(self.device_id).values["power"])
        self.assertEqual(len(manager.history("room-test", 20).items), 5)

    async def test_settings_change_while_waiting_drops_old_confirmation(self):
        manager = await self._manager()
        entered, release = self._pause_device_command("mode", "dry")
        task = asyncio.create_task(manager.inject(self._sample()))
        await asyncio.wait_for(entered.wait(), 3)
        await manager.configure("room-test", RoomAutomation(version=1, enabled=False), "system-demo")
        release.set()
        final = await task
        self.assertFalse(final.automation.enabled)
        self.assertEqual(final.last_run.results[0].outcome, "cancelled")
        self.assertNotEqual(self.devices.get(self.device_id).values["mode"], "dry")
        self.assertFalse(self.devices.get(self.device_id).values["power"])

    async def test_restart_rearms_manual_hold_and_expires_without_another_reading(self):
        manager = await self._manager()
        sample = await manager.inject(self._sample())
        await self._manual_off("pause")
        await self._wait_manual_success("pause")
        self.assertEqual(len(manager.latest()[0].holds), 1)
        await manager.shutdown()
        # 让手动接管只剩 1 秒，走一遍真实重启恢复和计时回调。
        with closing(self.database.connect()) as db, db:
            db.execute("""UPDATE device_commands SET finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-59 seconds')
                          WHERE request_id='pause'""")
        fresh = Workspace(self.database)
        self.addAsyncCleanup(fresh.control.shutdown)
        self.addAsyncCleanup(fresh.environment.shutdown)
        fresh.environment.restore_timers()
        restored = fresh.environment.latest()[0]
        self.assertEqual(restored.last_run.trigger, "reading")
        self.assertEqual(len(restored.holds), 1)
        with self.assertRaisesRegex(TemperatureSkip, "手动接管"):
            await fresh.temperature.start(self.devices.get(self.device_id), "room-test", "run-test", None)
        async with asyncio.timeout(5):
            while fresh.environment.latest()[0].last_run.trigger != "expired":
                await asyncio.sleep(.05)
        current = fresh.environment.latest()[0]
        self.assertEqual(current.holds, [])
        self.assertEqual(current.sample_id, sample.sample_id)
        self.assertTrue(self.devices.get(self.device_id).values["power"])
        self.assertEqual([r.trigger for r in fresh.environment.history("room-test", 1).items[0].runs],
                         ["reading", "expired"])

    async def test_adaptive_dry_mode_and_manual_priority(self):
        scene = AdaptiveScene(self.environment, self.devices, self.control)
        result = await scene.run(self._humid_sample(), None)
        self.assertIn("除湿", result[0])
        state = self.devices.get(self.device_id).values
        self.assertEqual((state["mode"], state["power"]), ("dry", True))
        await self._manual_off("override")
        await self._wait_manual_success("override")
        result = await scene.run(self._humid_sample(), None)
        self.assertIn("手动操作优先", result[0])
        self.assertFalse(self.devices.get(self.device_id).values["power"])

    async def test_adaptive_cannot_replace_active_temperature_strategy(self):
        scene = AdaptiveScene(self.environment, self.devices, self.control)
        await self._start_cooling(30)
        result = await scene.run(self._humid_sample(), None)
        self.assertIn("温控会话优先", result[0])
        self.assertEqual(self.devices.get(self.device_id).values["mode"], "cool")

    async def test_adaptive_stops_on_new_sample_during_ack(self):
        scene = AdaptiveScene(self.environment, self.devices, self.control)
        entered, release = self._pause_device_command("mode", "dry")
        task = asyncio.create_task(scene.run(self._humid_sample(), None))
        await asyncio.wait_for(entered.wait(), 3)
        self.environment.add_sample("room-test", 28, 33, 50, "summer", "simulation", occupied=False)
        release.set()
        result = await task
        self.assertIn("更新的读数", result[0])
        self.assertNotEqual(self.devices.get(self.device_id).values["mode"], "dry")
        self.assertFalse(self.devices.get(self.device_id).values["power"])

    async def test_move_ends_old_session_and_preserves_binding(self):
        await self._start_cooling(30)
        self.move_ac()
        current = self.manual.snapshot(self.device_id)
        self.assertEqual(current.room_id, "room-b")
        self.assertTrue(current.values["power"])
        self.assertEqual(self.temperature.sessions(), [])
        self.environment.add_sample("room-test", 19, 36, 75, "summer", "test")
        await self.temperature.recheck_room("room-test")
        self.assertEqual(self.manual.snapshot(self.device_id).version, current.version)
        with self.assertRaises(TemperatureSkip):
            await self.temperature.start(current, "room-test", "run-test", None)
        with closing(self.database.connect()) as connection:
            row = connection.execute("""
                SELECT ended_at, json_extract(calculation_json, '$.endReason')
                FROM temperature_sessions WHERE device_id = ?
            """, (self.device_id,)).fetchone()
            self.assertIsNotNone(row[0])
            self.assertIn("移动", row[1])

    async def test_move_cancels_temperature_command_awaiting_confirmation(self):
        await self._start_cooling(25.5)
        self.environment.add_sample("room-test", 30, 36, 75, "summer", "test")
        entered, release = self._pause_device_command("targetTemperature", 26)
        task = asyncio.create_task(self.temperature.recheck_room("room-test"))
        async with asyncio.timeout(5):
            await entered.wait()
            self.move_ac()
            release.set()
            await task
        state = self.manual.snapshot(self.device_id)
        self.assertEqual(state.room_id, "room-b")
        self.assertEqual(state.values["targetTemperature"], 24)
        self.assertFalse(state.values["power"])
        self.assertEqual(self.temperature.sessions(), [])

    async def test_manual_off_supersedes_reevaluation_waiting_on_target(self) -> None:
        await self._start_cooling(25.5)
        self.environment.add_sample("room-test", 30, 36, 75, "summer", "test")
        entered, release = self._pause_device_command("targetTemperature", 26)
        queue = self.events.subscribe()
        recheck = asyncio.create_task(self.temperature.recheck_room("room-test"))
        async with asyncio.timeout(5):
            await entered.wait()
            await self._manual_off("manual-during-recheck")
            release.set()
            await recheck
            await self._wait_manual_success("manual-during-recheck")

        self.assertFalse(self.manual.snapshot(self.device_id).values["power"])
        self.assertEqual(self.temperature.sessions(), [])
        statuses = []
        while not queue.empty():
            event = queue.get_nowait()
            if event["type"] == "temperature.session":
                statuses.append(event["data"]["status"])
        self.assertEqual(statuses, ["ended"])

    async def test_manual_off_supersedes_start_with_unconfirmed_power_on(self) -> None:
        entered, release = self._pause_device_command("power", True)
        queue = self.events.subscribe()
        start = asyncio.create_task(self._start_cooling(30))
        async with asyncio.timeout(5):
            await entered.wait()
            await self._manual_off("manual-during-start")
            release.set()
            with self.assertRaises(TemperatureSkip):
                await start
            await self._wait_manual_success("manual-during-start")

        self.assertFalse(self.manual.snapshot(self.device_id).values["power"])
        self.assertEqual(self.temperature.sessions(), [])
        while not queue.empty():
            event = queue.get_nowait()
            self.assertNotEqual(event["type"], "temperature.session")
            if event["type"] == "device.state":
                self.assertFalse(event["data"]["values"]["power"])

    async def test_replay_of_completed_manual_command_preserves_new_session(self) -> None:
        first = await self._manual_off("previous-manual")
        self.assertTrue(first.created)
        await self._wait_manual_success("previous-manual")
        await self._start_cooling(25.5)
        before = self.temperature.sessions()
        replay = await self._manual_off("previous-manual")
        self.assertFalse(replay.created)
        self.assertEqual(replay.command.status, "succeeded")
        self.assertEqual(self.temperature.sessions(), before)

    async def test_new_reading_reevaluates_the_previous_confirmed_result(self) -> None:
        await self._start_cooling(25.5)
        self.environment.add_sample("room-test", 30, 36, 75, "summer", "test")
        entered, release = self._pause_device_command("targetTemperature", 26)
        previous = asyncio.create_task(self.temperature.recheck_room("room-test"))
        async with asyncio.timeout(5):
            await entered.wait()
            self.environment.add_sample("room-test", 25, 36, 75, "summer", "test")
            latest = asyncio.create_task(self.temperature.recheck_room("room-test"))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(previous, latest)

        self.assertFalse(self.manual.snapshot(self.device_id).values["power"])
        session = self.temperature.sessions()[0]
        self.assertEqual(session.last_decision["indoorTemperature"], 25.0)
