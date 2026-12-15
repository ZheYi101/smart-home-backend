from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from app.application.layout import (
    CreateHome, Dimensions, DoorSwing, Doorway, FloorPosition, ImportItems, Item, LayoutError,
    ManageLayout, Point, Room, SaveFloor, Wall, WallPosition, Window,
)
from app.persistence.layout import SQLiteLayoutRepository
from app.persistence.sqlite import SQLiteDatabase


def point(x, y):
    return Point(x_cm=x, y_cm=y)


def room(name, x1, y1, x2, y2):
    return Room(
        id=name, name=name, ceiling_height_cm=280,
        vertices=[point(x1, y1), point(x2, y1), point(x2, y2), point(x1, y2)],
    )


class LayoutValidationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = SQLiteDatabase(Path(temp.name) / "home.sqlite3")
        self.database.initialize()
        self.layouts = ManageLayout(SQLiteLayoutRepository(self.database))
        self.first, self.second = self.layouts.create(CreateHome(floor_count=2)).floors
        self.left = room("left", 0, 0, 400, 600)
        self.right = room("right", 400, 0, 800, 600)
        self.wall = Wall(id="w", start=point(400, 0), end=point(400, 600),
                         thickness_cm=14, height_cm=280)
        self.lamp = Item(
            id="lamp", name="落地灯", item_type_id="builtin.lamp", room_id="left",
            anchor_type="floor", dimensions=Dimensions(width_cm=30, depth_cm=30, height_cm=140),
            position=FloorPosition(x_cm=100, y_cm=100, z_cm=70),
        )
        self.ac = Item(
            id="ac", name="空调", item_type_id="builtin.air-conditioner", room_id="left",
            wall_id="w", anchor_type="wall", dimensions=Dimensions(width_cm=90, depth_cm=28, height_cm=28),
            position=WallPosition(offset_cm=200, z_cm=220),
        )

    def save(self, floor_id, rooms, **contents):
        floor = self.layouts.floor(floor_id)
        return self.layouts.save_floor(floor_id, SaveFloor(
            revision=floor.revision, home_revision=floor.home_revision, rooms=rooms,
            walls=[self.wall], **contents,
        ))

    def test_curtain_requires_window_on_same_wall(self):
        curtain = Item(
            id="curtain", name="窗帘", item_type_id="builtin.curtain", room_id="left",
            wall_id="w", anchor_type="wall",
            dimensions=Dimensions(width_cm=120, depth_cm=12, height_cm=220),
            position=WallPosition(offset_cm=200, z_cm=110),
        )
        with self.assertRaises(LayoutError) as failed:
            self.save(self.first.id, [self.left], items=[curtain])
        self.assertEqual(failed.exception.code, "ITEM_REQUIRES_WINDOW")

        window = Window(
            id="win", name="窗户", item_type_id="builtin.window", wall_id="w", room_id="left",
            offset_cm=200, width_cm=100, bottom_cm=90, height_cm=120,
        )
        saved = self.save(self.first.id, [self.left], items=[curtain], windows=[window])
        self.assertEqual([item.id for item in saved.items], ["curtain"])

    def test_item_cannot_block_doorway_clearance(self):
        doorway = Doorway(
            id="door", name="门洞", item_type_id="builtin.doorway", wall_id="w",
            room_ids=["left", "right"], offset_cm=300, width_cm=90, bottom_cm=0, height_cm=210,
        )
        blocking = self.lamp.model_copy(update={
            "position": FloorPosition(x_cm=360, y_cm=300, z_cm=70),
        })
        with self.assertRaises(LayoutError) as failed:
            self.save(self.first.id, [self.left, self.right], items=[blocking], doorways=[doorway])
        self.assertEqual(failed.exception.code, "ITEM_BLOCKS_DOORWAY")

        saved = self.save(self.first.id, [self.left, self.right], items=[self.lamp], doorways=[doorway])
        self.assertEqual([item.id for item in saved.items], ["lamp"])


    def import_to(self, floor, items):
        return self.layouts.import_items(floor.id, ImportItems(
            format_version=2, revision=floor.revision, home_revision=floor.home_revision,
            items=items,
        ))

    def test_export_and_import_on_another_floor_rebuilds_room_and_device(self):
        saved = self.save(self.first.id, [self.left], items=[self.lamp, self.ac])
        exported = self.layouts.export_items(saved.id)
        target = self.save(self.second.id, [room("study", 0, 0, 400, 600)])
        copies = [item.model_copy(update={"id": item.id + "-copy"}) for item in exported.items]
        self.assertTrue(all(item.device_id is None for item in copies))
        imported = self.import_to(target, copies)
        self.assertEqual([item.room_id for item in imported.items], ["study", "study"])
        devices = {item.device_id for item in saved.items + imported.items}
        self.assertNotIn(None, devices)
        self.assertEqual(len(devices), 4)
        self.assertEqual(self.layouts.floor(target.id), imported)

    def test_ambiguous_wall_or_missing_wall_cancels_whole_import(self):
        target = self.save(self.second.id, [self.left, self.right])
        for wall_id, code in [("w", "IMPORT_ROOM_UNRESOLVED"), ("missing", "UNKNOWN_WALL")]:
            with self.subTest(wall_id=wall_id):
                ac = self.ac.model_copy(update={"room_id": "source", "wall_id": wall_id})
                with self.assertRaises(LayoutError) as failed:
                    self.import_to(target, [self.lamp, ac])
                self.assertEqual(failed.exception.code, code)
                self.assertEqual(self.layouts.floor(target.id), target)
        imported = self.import_to(target, [self.ac])
        self.assertEqual(imported.items[0].room_id, "left")

    def test_unknown_template_rolls_back_device_and_json_writes(self):
        target = self.save(self.first.id, [self.left])
        invalid = self.ac.model_copy(update={"item_type_id": "missing"})
        with self.assertRaises(LayoutError) as failed:
            self.import_to(target, [self.lamp, invalid])
        self.assertEqual(failed.exception.code, "UNKNOWN_ITEM_TYPE")
        self.assertEqual(self.layouts.floor(target.id), target)
        with closing(self.database.connect()) as connection:
            for table in ("items", "devices"):
                self.assertEqual(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_instance_fields_and_imports_follow_the_template(self):
        target = self.save(self.first.id, [self.left])
        for kind, values, code in [
            ("sofa", {"material": "不存在"}, "INVALID_PROPERTY"),
            ("sofa", {"color": "red"}, "INVALID_PROPERTY"),
            ("dining-table", {"seats": 13}, "INVALID_PROPERTY"),
            ("dining-table", {"seats": True}, "INVALID_PROPERTY"),
            ("lamp", {"other": False}, "UNKNOWN_PROPERTY"),
        ]:
            with self.subTest(values=values):
                extra = self.lamp.model_copy(update={
                    "id": "copy", "item_type_id": f"builtin.{kind}", "properties": values,
                })
                with self.assertRaises(LayoutError) as failed:
                    self.import_to(target, [self.lamp, extra])
                self.assertEqual(failed.exception.code, code)
                self.assertEqual(failed.exception.details["elementId"], "copy")
                self.assertEqual(self.layouts.floor(target.id), target)
                with self.assertRaises(LayoutError):
                    self.save(target.id, [self.left], items=[extra])
        valid = self.lamp.model_copy(update={"properties": {"mount": "台灯"}})
        self.assertEqual(self.import_to(target, [valid]).items[0].properties, valid.properties)

    def test_wall_height_includes_room_floor_offset(self):
        self.left.floor_offset_cm = 10
        self.left.ceiling_height_cm = 270
        for height in (100, 243):
            self.wall.height_cm = height
            with self.assertRaises(LayoutError) as failed:
                self.save(self.first.id, [self.left], items=[self.ac])
            self.assertEqual(failed.exception.code, "WALL_ITEM_OUTSIDE_WALL")
        self.wall.height_cm = 244
        self.save(self.first.id, [self.left], items=[self.ac])

    def test_openings_need_full_width_contact_on_the_correct_sides(self):
        door = Doorway(id="door", name="门", item_type_id="builtin.smart-door",
                       wall_id="w", room_ids=["left", "right"], offset_cm=200,
                       width_cm=100, height_cm=210)
        window = Window(id="window", name="窗", item_type_id="builtin.window",
                        wall_id="w", room_id="left", offset_cm=200, width_cm=100,
                        height_cm=120, bottom_cm=90)
        partial = [room("left", 0, 0, 400, 150), room("right", 400, 250, 800, 600)]
        for contents in ({"doorways": [door]}, {"windows": [window]}):
            with self.assertRaises(LayoutError) as failed:
                self.save(self.first.id, partial, **contents)
            self.assertEqual(failed.exception.code, "ROOM_NOT_ADJACENT")
        self.wall.start, self.wall.end = self.wall.end, self.wall.start
        window.room_id = None
        window.offset_cm = 450
        saved = self.save(self.first.id, [self.left, self.right], doorways=[door], windows=[window])
        self.assertIsNotNone(saved.doorways[0].device_id)
        self.assertIsNone(saved.windows[0].room_id)

    def test_door_swing_is_saved_with_the_layout(self):
        door = Doorway(
            id="door", name="门洞", item_type_id="builtin.doorway", wall_id="w",
            room_ids=["left", "right"], offset_cm=300, width_cm=90, bottom_cm=0, height_cm=210,
            swing=DoorSwing(room_id="right", hinge="end"),
        )
        saved = self.save(self.first.id, [self.left, self.right], doorways=[door])
        self.assertEqual(saved.doorways[0].swing, DoorSwing(room_id="right", hinge="end"))
        # 重新读取会经过快照 JSON，开向和铰链端都不能丢。
        self.assertEqual(self.layouts.floor(self.first.id).doorways[0].swing,
                         DoorSwing(room_id="right", hinge="end"))

        with self.assertRaises(LayoutError) as failed:
            self.save(self.first.id, [self.left, self.right], doorways=[
                door.model_copy(update={"swing": DoorSwing(room_id="missing")})])
        self.assertEqual(failed.exception.code, "INVALID_DOOR_SWING")
