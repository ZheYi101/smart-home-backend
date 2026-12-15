from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app.persistence.accounts import SQLiteAccounts
from app.persistence.sqlite import MIGRATIONS, SQLiteDatabase


class AccountMigrationTest(unittest.TestCase):
    def test_preserves_owner_and_opens_blank_workspace_for_former_member(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = SQLiteDatabase(Path(tmp) / "old.sqlite3")
            with closing(database.connect()) as db, db:
                for migration in MIGRATIONS[:7]:
                    db.executescript(migration.read_text(encoding="utf-8"))
                db.executemany("INSERT INTO users VALUES (?, ?, '姓名', ?, 'old-digest', 0)",
                               [("a", "original", "admin"), ("b", "former", "member")])
                db.execute("INSERT INTO sessions VALUES ('old', 'b', '2099-01-01', NULL)")
                db.execute("INSERT INTO homes(id, name, layout_json, revision) VALUES ('home', '旧宅', '{}', 27)")
                db.execute("INSERT INTO floors VALUES ('f', 'home', '二楼', 12, 'then')")
                db.execute("UPDATE item_types SET name='自选灯' WHERE id='builtin.lamp'")
                db.execute("INSERT INTO rooms(id, name) VALUES ('r', '客厅')")
                db.execute("INSERT INTO environment_samples(room_id, observed_at, source) VALUES ('r', 'then', 'test')")
            database.initialize()
            database.initialize()
            self.assertEqual(len(list(Path(tmp).glob("old.sqlite3.pre008-*"))), 1)
            with closing(database.for_owner("a").connect()) as db:
                self.assertEqual(tuple(db.execute("SELECT name, revision FROM own_homes").fetchone()), ("旧宅", 27))
                self.assertEqual(db.execute("SELECT revision FROM own_floors").fetchone()[0], 12)
                self.assertEqual(db.execute("SELECT room_id FROM own_environment_samples").fetchone()[0], "r")
                self.assertEqual(db.execute("SELECT name FROM own_item_types WHERE id='builtin.lamp'").fetchone()[0], "自选灯")
                self.assertIsNone(db.execute("SELECT 1 FROM sessions").fetchone())
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            with closing(database.for_owner("b").connect()) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM own_homes").fetchone())
                self.assertEqual(db.execute("SELECT count(*) FROM own_item_types").fetchone()[0], 16)
                self.assertIsNone(db.execute("SELECT 1 FROM own_item_types WHERE name='自选灯'").fetchone())
                self.assertEqual(tuple(db.execute("SELECT role, password_hash FROM users WHERE id='b'").fetchone()),
                                 ("admin", "old-digest"))
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO environment_samples(room_id, observed_at, source) VALUES ('r', 'now', 'test')")

    def test_first_local_setup_adopts_pre_account_data_without_reassigning_actors(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = SQLiteDatabase(Path(tmp) / "legacy.sqlite3")
            with closing(database.connect()) as db, db:
                for migration in MIGRATIONS[:7]:
                    db.executescript(migration.read_text(encoding="utf-8"))
                db.execute("INSERT INTO homes(id, name, layout_json, revision) VALUES ('home', '无账号旧宅', '{}', 7)")
                db.execute("INSERT INTO floors VALUES ('f', 'home', '原一楼', 1, 'now')")
                db.execute("INSERT INTO rooms(id, name) VALUES ('r', '原客厅')")
                db.execute("INSERT INTO environment_samples(room_id, observed_at, source) VALUES ('r','now','test')")
                db.execute("UPDATE item_types SET name='定制沙发' WHERE id='builtin.sofa'")
                db.execute("""
                    INSERT INTO scene_runs(id,scene_id,request_id,actor_id,status,config_snapshot_json,created_at)
                    VALUES ('oldrun','scene-home','old','system-demo','succeeded','{}','now')
                """)
            database.initialize()
            accounts = SQLiteAccounts(database)
            self.assertTrue(accounts.needs_setup())
            first = accounts.create("first", "digest", first_admin=True)
            second = accounts.create("other", "digest", first_admin=False)
            database.initialize()
            with closing(database.for_owner(first.id).connect()) as db:
                self.assertEqual(db.execute("SELECT name FROM own_homes").fetchone()[0], "无账号旧宅")
                self.assertEqual(db.execute("SELECT name FROM own_floors").fetchone()[0], "原一楼")
                self.assertEqual(db.execute("SELECT actor_id FROM own_scene_runs").fetchone()[0], "system-demo")
                self.assertEqual(db.execute("SELECT name FROM own_item_types WHERE id='builtin.sofa'").fetchone()[0],
                                 "定制沙发")
                self.assertEqual(db.execute("SELECT room_id FROM own_environment_samples").fetchone()[0], "r")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            with closing(database.for_owner(second.id).connect()) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM own_homes").fetchone())
                self.assertIsNone(db.execute("SELECT 1 FROM own_scene_runs").fetchone())
                self.assertEqual(db.execute("SELECT name FROM own_item_types WHERE id='builtin.sofa'").fetchone()[0],
                                 "基础沙发")
