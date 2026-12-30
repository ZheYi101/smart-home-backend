from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from pathlib import Path
import tempfile
from threading import Barrier
import unittest

from app.application.layout import FloorDraft, LayoutError, ManageLayout, PreviewArchive, SaveFloor, SaveHome
from app.domain.devices import DeviceError
from app.domain.scenes import SceneAction, SceneConditions, SceneError
from app.persistence.devices import SQLiteDeviceRepository
from app.persistence.environment import SQLiteEnvironmentRepository
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.scenes import SQLiteSceneRepository
from app.persistence.sqlite import SQLiteDatabase
from tests.test_custom_scenes import place_devices


def draft(floor):
    return FloorDraft(**floor.model_dump(include=FloorDraft.model_fields.keys()))


def change(floor, **updates):
    fields = floor.model_dump(include=SaveFloor.model_fields.keys())
    return SaveFloor(**{**fields, **updates})


class FloorLifecycleTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = SQLiteDatabase(Path(root.name) / "home.db")
        self.db.initialize()
        self.light, self.ac = place_devices(self.db, floor_count=2)
        repository = SQLiteLayoutRepository(self.db)
        self.layout = ManageLayout(repository)
        self.devices = SQLiteDeviceRepository(self.db, repository.item_locations)
        self.scenes = SQLiteSceneRepository(self.db, repository.item_locations)
        self.env = SQLiteEnvironmentRepository(self.db)
        self.home = self.layout.read()
        self.first, self.second = self.home.floors

    def whole(self, *floors, removed=(), token=None):
        return SaveHome(name=self.home.name, boundary=self.home.boundary, revision=self.home.revision,
                        default_floor_height_cm=self.home.default_floor_height_cm,
                        floors=list(floors), removed_floor_ids=list(removed), archive_token=token)

    def preview(self):
        return self.layout.preview_archive(PreviewArchive(
            revision=self.home.revision, removed_floor_ids=[self.first.id],
        ))

    def remove(self, token):
        return self.layout.save(self.whole(draft(self.second), removed=[self.first.id], token=token))

    def test_actual_two_writers_keep_both_floors_but_same_floor_and_future_versions_conflict(self):
        gate = Barrier(2)

        def write(floor, room):
            manager = ManageLayout(SQLiteLayoutRepository(self.db))
            gate.wait(timeout=5)
            return manager.save_floor(floor.id, change(floor, rooms=[room]))

        original = self.first.rooms[0]
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(write, self.first, original.model_copy(update={"name": "楼下"})),
                       executor.submit(write, self.second, original.model_copy(update={"id": "up", "name": "楼上"}))]
        versions = [result.result().home_revision for result in futures]
        self.assertEqual(sorted(versions), [self.home.revision + 1, self.home.revision + 2])
        current = self.layout.read()
        self.assertEqual([f.rooms[0].name for f in current.floors], ["楼下", "楼上"])
        self.assertEqual(self.devices.get(self.light).floor_id, self.first.id)
        with self.assertRaisesRegex(LayoutError, "已被更新"):
            self.layout.save_floor(self.first.id, change(self.first))
        with self.assertRaisesRegex(LayoutError, "已被更新"):
            self.layout.save_floor(self.second.id, change(current.floors[1], home_revision=current.revision + 1))
        with self.assertRaisesRegex(LayoutError, "已被更新"):
            self.layout.save(self.whole(draft(self.first), draft(self.second)))
        self.assertEqual(self.layout.read(), current)

    def test_reorder_uses_ids_recalculates_elevation_preserves_devices_and_invalidates_stale_structure(self):
        upper = draft(self.second)
        upper.height_cm = 326
        saved = self.layout.save(self.whole(upper, draft(self.first)))
        self.assertEqual([f.id for f in saved.floors], [self.second.id, self.first.id])
        self.assertEqual([f.level for f in saved.floors], [0, 1])
        self.assertEqual([f.elevation_cm for f in saved.floors], [0, 326])
        self.assertEqual(saved.total_height_cm, 606)
        self.assertEqual(saved.floors[1].items, self.first.items)
        self.assertEqual(self.devices.get(self.light).floor_id, self.first.id)
        with self.assertRaisesRegex(LayoutError, "已被更新"):
            self.layout.save_floor(self.first.id, change(self.first))

    def test_no_silent_omission_or_reuse_and_no_archiving_every_saved_floor(self):
        with self.assertRaisesRegex(LayoutError, "明确"):
            self.layout.save(self.whole(draft(self.second)))
        with self.assertRaisesRegex(LayoutError, "重新核对"):
            self.remove(None)
        with self.assertRaisesRegex(LayoutError, "至少保留"):
            self.layout.save(self.whole(FloorDraft(id="new", name="新层"), removed=[self.first.id, self.second.id]))
        token = self.preview().token
        merged = draft(self.second)
        merged.rooms = self.first.rooms
        with self.assertRaisesRegex(LayoutError, "同时迁入"):
            self.layout.save(self.whole(merged, removed=[self.first.id], token=token))
        self.assertEqual(self.layout.read(), self.home)
        self.home = self.remove(token)
        self.assertEqual(len(self.home.floors), 1)
        with self.assertRaisesRegex(LayoutError, "不能复用"):
            self.layout.save(self.whole(draft(self.home.floors[0]), FloorDraft(id=self.first.id, name="复用")))
        with self.assertRaisesRegex(LayoutError, "楼层不存在"):
            self.layout.save_floor(self.first.id, change(self.first))

    def test_command_acknowledgement_is_atomic_and_late_replies_are_rejected(self):
        original = self.devices.get(self.light)
        self.devices.create_command(self.light, "late", "power", True)
        self.devices.set_command_status(self.light, "late", "timed_out")
        with self.assertRaisesRegex(RuntimeError, "取消旧回执"):
            self.devices.apply_state(self.light, {"power": True}, "late")
        self.assertEqual(self.devices.get(self.light), original)
        self.assertEqual(self.devices.command(self.light, "late").status, "timed_out")
        self.devices.create_command(self.light, "ok", "power", True)
        self.devices.set_command_status(self.light, "ok", "running")
        after = self.devices.apply_state(self.light, {"power": True}, "ok")
        self.assertEqual(after.version, original.version + 1)
        self.assertEqual(self.devices.command(self.light, "ok").status, "succeeded")
        self.assertEqual(self.devices.recover_interrupted_commands(), 0)
        with closing(self.db.connect()) as db:
            rows = list(db.execute("""SELECT command_request_id FROM own_device_state_history
                                      WHERE device_id=? AND command_request_id IS NOT NULL""", (self.light,)))
            self.assertEqual([r[0] for r in rows], ["ok"])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(list(db.execute("PRAGMA foreign_key_check")), [])

    def test_room_batch_releases_transactions_and_does_not_share_connections_across_accounts(self):
        other = self.db.for_owner("second")
        with self.devices.batch():
            with self.db.session() as reader:
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT current_owner()").fetchone()[0], "system-demo")
                with other.session() as independent:
                    self.assertIsNot(reader, independent)
                    self.assertEqual(independent.execute("SELECT current_owner()").fetchone()[0], "second")
            with self.devices.batch(), self.db.session() as writer:
                self.assertIs(reader, writer)
                self.assertFalse(writer.in_transaction)
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE devices SET online=0 WHERE id=?", (self.light,))
            self.assertTrue(self.devices.get(self.light).online)
        with self.assertRaises(sqlite3.ProgrammingError):
            reader.execute("SELECT 1")

    def test_queued_commands_active_runs_and_changed_references_abort_without_partial_writes(self):
        before = self.preview()
        self.devices.create_command(self.light, "pending", "power", True)
        with self.assertRaisesRegex(LayoutError, "设备命令"):
            self.remove(before.token)
        self.devices.set_command_status(self.light, "pending", "succeeded")
        scene = self.scenes.create_scene("到家", True, SceneConditions(), [
            SceneAction(position=0, action_type="device_command", device_id=self.light, capability="power", value=True),
        ])
        with self.assertRaisesRegex(LayoutError, "重新核对"):
            self.remove(before.token)
        impact = self.preview()
        run, _ = self.scenes.create_run(scene, "busy", {}, scene.actions)
        self.scenes.save_scene(scene.id, True, scene.conditions, [])
        with self.assertRaisesRegex(LayoutError, "场景执行"):
            self.remove(impact.token)
        self.assertEqual(self.layout.read(), self.home)
        self.assertIsNotNone(self.devices.get(self.ac))
        self.assertEqual(self.scenes.get_run(run.id).status, "pending")

    def test_archive_retains_snapshot_and_history_reindexes_actions_and_ends_temperature(self):
        room = self.first.rooms[0].model_copy(update={"id": "studio", "name": "画室"})
        lamp = self.first.items[0].model_copy(update={"id": "new", "room_id": "studio", "device_id": None})
        self.second = self.layout.save_floor(self.second.id, change(self.second, rooms=[room], items=[lamp]))
        self.home = self.layout.read()
        keep = self.second.items[0].device_id
        scene = self.scenes.create_scene("晚间", True, SceneConditions(), [
            SceneAction(position=0, action_type="dynamic_temperature", device_id=self.ac),
            SceneAction(position=1, action_type="device_command", device_id=keep, capability="power", value=True,
                        delay_ms=220),
        ])
        run, _ = self.scenes.create_run(scene, "evening", {}, scene.actions)
        for i in (0, 1):
            self.scenes.finish_step(run.id, i, "succeeded")
        self.scenes.set_run_status(run.id, "succeeded", finished=True)
        self.env.add_sample("living", 30, 32, 40, "summer", "test")
        self.env.create_session(self.ac, run.id, "living", "cool", 24, {})
        self.devices.create_command(self.light, "done", "power", True)
        self.devices.set_command_status(self.light, "done", "succeeded")
        impact = self.preview()
        self.assertEqual((impact.room_count, impact.element_count, impact.device_count, impact.session_count),
                         (1, 2, 2, 1))
        self.assertEqual(impact.scene_names, ["晚间"])
        self.assertEqual(impact.action_count, 1)
        self.remove(impact.token)
        self.assertIsNone(self.devices.get(self.light))
        self.assertIsNone(self.devices.get(self.ac))
        self.assertIsNotNone(self.devices.get(keep))
        self.assertEqual(self.env.active_sessions(), [])
        saved = self.scenes.get_scene(scene.id)
        self.assertFalse(saved.enabled)
        self.assertEqual([(a.position, a.device_id, a.delay_ms) for a in saved.actions], [(0, keep, 220)])
        history = self.scenes.get_run(run.id)
        self.assertEqual(history.status, "succeeded")
        self.assertEqual(history.steps[0].device_id, self.ac)
        with self.assertRaises(SceneError):
            self.scenes.create_run(scene, "race", {}, scene.actions)
        with self.assertRaises(SceneError):
            self.scenes.save_scene(scene.id, True, scene.conditions, scene.actions)
        with self.assertRaises(DeviceError):
            self.devices.create_command(self.light, "race", "power", True)
        self.assertEqual(self.scenes.get_scene(scene.id), saved)
        with closing(self.db.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM own_floors").fetchone()[0], 1)
            archived = json.loads(db.execute("SELECT archive_json FROM floors WHERE archived_at IS NOT NULL").fetchone()[0])
            self.assertEqual(archived["layout"]["floors"][0]["rooms"][0]["id"], "living")
            self.assertEqual(archived["sceneActions"][0]["device_id"], self.ac)
            self.assertEqual(db.execute("SELECT count(*) FROM own_device_commands").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM own_environment_samples").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
