"""从 HTTP 入口检查账号隔离、Cookie、幂等键和断线权限。"""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time
import unittest

import uvicorn
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from app.main import create_app
from app.persistence.sqlite import SQLiteDatabase


class AccessTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "access.sqlite3"
        self.database = SQLiteDatabase(path)
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        self.host = "127.0.0.1:" + str(sock.getsockname()[1])
        self.ws = "ws://" + self.host + "/ws/state"
        server = uvicorn.Server(uvicorn.Config(create_app(path), log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def finish():
            server.should_exit = True
            thread.join(5)
            self.assertFalse(thread.is_alive())

        self.addCleanup(finish)
        for _ in range(250):
            if server.started:
                break
            time.sleep(.02)
        self.assertTrue(server.started)
        self.admin = {"username": "admin-test", "password": secrets.token_urlsafe(18)}

    def api(self, status, path, data=None, cookie="", method=None, origin=None, account=None):
        with closing(HTTPConnection(self.host, timeout=5)) as http:
            headers = {"Cookie": cookie, "Content-Type": "application/json",
                       "Origin": origin or "http://" + self.host}
            if account:
                headers["X-Account-Id"] = account
            body = json.dumps(data) if data is not None else None
            http.request(method or ("GET" if data is None else "POST"), "/api/" + path, body, headers)
            response = http.getresponse()
            content = response.read()
            self.assertEqual(response.status, status, (path, content))
            cookie = response.getheader("Set-Cookie", "")
            if cookie:
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=strict", cookie)
            return json.loads(content) if content else None, cookie.split(";")[0]

    def test_registration_scope_and_logout(self):
        self.api(401, "devices")
        self.assertEqual(self.api(401, "auth/me")[0]["code"], "SETUP_REQUIRED")
        self.api(403, "auth/setup", self.admin, origin="https://other.invalid")
        self.api(422, "auth/setup", dict(self.admin, password="short"))
        self.api(409, "auth/register", self.admin)
        first, owner = self.api(201, "auth/setup", self.admin)
        self.api(409, "auth/setup", self.admin)
        self.api(401, "auth/login", dict(self.admin, password="wrong"))
        self.assertEqual(self.api(200, "auth/me", cookie=owner)[0]["role"], "admin")
        credentials = {"username": "member", "password": secrets.token_urlsafe(18)}
        self.api(404, "auth/members", credentials, owner)
        self.api(403, "auth/register", credentials, origin="https://other.invalid")
        self.api(409, "auth/register", dict(self.admin, username="ADMIN-TEST"))
        second, member = self.api(201, "auth/register", credentials)
        self.assertNotEqual(first["id"], second["id"])
        self.api(403, "home", {}, owner, origin="https://other.invalid")
        self.api(201, "home", {"name": "旧宅"}, owner)
        self.api(409, "home", {}, owner)
        self.api(404, "home", cookie=member)
        self.api(401, "home", {}, member, account=first["id"])
        self.api(201, "home", {"name": "新宅"}, member, account=second["id"])
        self.assertEqual(self.api(200, "home", cookie=owner)[0]["name"], "旧宅")
        self.assertEqual(self.api(200, "home", cookie=member)[0]["name"], "新宅")
        run = {"requestId": "run-test", "context": {}}
        previous, _ = self.api(202, "scenes/scene-home/run", run, member)
        self.assertEqual(self.api(202, "scenes/scene-home/run", run, member)[0]["runId"], previous["runId"])
        other, _ = self.api(202, "scenes/scene-home/run", run, owner)
        self.assertNotEqual(previous["runId"], other["runId"])
        self.api(404, "scene-runs/" + previous["runId"], cookie=owner)
        self.api(409, "scenes/scene-home/run", dict(run, context={"confirmedEmpty": True}), member)
        with closing(self.database.connect()) as db:
            self.assertFalse(any(row[0] == member.split("=")[1]
                                 for row in db.execute("SELECT token_digest FROM sessions")))
            self.assertTrue(all(row[0] != credentials["password"]
                                for row in db.execute("SELECT password_hash FROM users")))
        self.api(204, "auth/logout", {}, member)
        self.api(401, "home", cookie=member)

    def _setup_lamp(self, *, register=False):
        _, owner = self.api(201, "auth/register" if register else "auth/setup",
                            dict(self.admin, username="test-b") if register else self.admin)
        home, _ = self.api(201, "home", {}, owner)
        floor = home["floors"][0]
        layout = {
            "revision": floor["revision"], "homeRevision": home["revision"],
            "rooms": [{"id": "r", "name": "主卧", "vertices": floor["boundary"],
                       "floorOffsetCm": 0, "ceilingHeightCm": 280}],
            "items": [{"id": "l", "itemTypeId": "builtin.lamp", "name": "灯",
                       "anchorType": "floor", "roomId": "r",
                       "dimensions": {"widthCm": 30, "depthCm": 30, "heightCm": 140},
                       "position": {"xCm": 150, "yCm": 150, "zCm": 70}}],
        }
        self.api(200, f"floors/{floor['id']}/layout", layout, owner, "PUT")
        return owner

    def _setup_window(self):
        _, owner = self.api(201, "auth/setup", self.admin)
        home, _ = self.api(201, "home", {}, owner)
        floor = home["floors"][0]
        layout = {
            "revision": floor["revision"], "homeRevision": home["revision"],
            "rooms": [{"id": "r", "name": "主卧", "vertices": floor["boundary"],
                       "floorOffsetCm": 0, "ceilingHeightCm": 280}],
            "walls": [{"id": "w", "start": {"xCm": 0, "yCm": 600},
                       "end": {"xCm": 800, "yCm": 600}, "thicknessCm": 12, "heightCm": 280}],
            "windows": [{"id": "win", "itemTypeId": "builtin.motorized-window", "name": "窗",
                         "wallId": "w", "roomId": "r", "offsetCm": 200, "widthCm": 100,
                         "bottomCm": 90, "heightCm": 120}],
        }
        self.api(200, f"floors/{floor['id']}/layout", layout, owner, "PUT")
        device_id = self.api(200, "devices", cookie=owner)[0]["items"][0]["deviceId"]
        return owner, device_id

    def test_mutually_exclusive_window_commands_recheck_after_queue(self):
        owner, device_id = self._setup_window()
        endpoint = f"devices/{device_id}/commands"
        self.api(200, f"simulation/devices/{device_id}/fault", {"delayMs": 600}, owner)
        for key, value in (("opening", 55), ("locked", True)):
            self.api(202, endpoint, {"requestId": key, "capability": key, "value": value}, owner)
        for _ in range(160):
            lock = self.api(200, f"{endpoint}/locked", cookie=owner)[0]
            if lock["status"] not in ("pending", "running"):
                break
            time.sleep(.02)
        device = self.api(200, f"devices/{device_id}", cookie=owner)[0]
        self.assertEqual(device["values"], {"opening": 55, "locked": False})
        self.assertEqual(lock["status"], "failed")
        self.assertIn("关闭", lock["reason"])

    def test_window_lock_requires_closed_and_unlocked(self):
        owner, device_id = self._setup_window()
        endpoint = f"devices/{device_id}/commands"

        def command(capability, value, status=202):
            key = f"{capability}-{time.time_ns()}"
            body, _ = self.api(status, endpoint,
                               {"requestId": key, "capability": capability, "value": value}, owner)
            if status != 202:
                return body
            for _ in range(100):
                current = self.api(200, f"{endpoint}/{key}", cookie=owner)[0]
                if current["status"] not in ("pending", "running"):
                    self.assertEqual(current["status"], "succeeded", current)
                    return current
                time.sleep(.02)
            self.fail("命令未在预期时间内完成")

        command("opening", 0)
        command("locked", True)
        self.assertEqual(command("opening", 50, 409)["code"], "DEVICE_LOCKED")
        command("locked", False)
        command("opening", 50)
        self.assertEqual(command("locked", True, 409)["code"], "DEVICE_MUST_BE_CLOSED")

    def test_overlapping_local_ids_do_not_share_state_events_or_history(self):
        first = self._setup_lamp()
        device_id = self.api(200, "devices", cookie=first)[0]["items"][0]["deviceId"]
        second = self._setup_lamp(register=True)
        other = self.api(200, "devices", cookie=second)[0]["items"]
        self.assertEqual(len(other), 1)
        self.assertNotEqual(other[0]["deviceId"], device_id)
        self.api(404, "devices/" + device_id, cookie=second)
        self.api(404, f"simulation/devices/{device_id}/fault", cookie=second)
        profile = {"name": "书房开关", "capabilities": [
            {"key": "power", "valueType": "boolean", "writable": True, "defaultValue": False}]}
        with connect(self.ws, additional_headers={"Cookie": second}) as ws:
            self.assertEqual(json.loads(ws.recv(timeout=3))["data"]["deviceId"], other[0]["deviceId"])
            self.api(201, "device-types", profile, first)
            self.api(201, "simulation/environment", {
                "roomId": "r", "indoorTemperature": 27, "outdoorTemperature": 30,
                "humidityPercent": 60, "illuminanceLux": 80, "occupied": True}, first)
            with self.assertRaises(TimeoutError):
                ws.recv(timeout=.25)
            self.api(201, "device-types", profile, second)
            self.assertEqual(json.loads(ws.recv(timeout=3))["data"]["scope"], "catalog")
        with closing(self.database.connect()) as db:
            self.assertEqual(db.execute("SELECT count(DISTINCT owner_id) FROM rooms WHERE id='r'").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM environment_samples").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        readings = self.api(200, "env/latest", cookie=second)[0]["items"]
        self.assertFalse(any(r.get("indoorTemperature") == 27 for r in readings))

    def test_one_shot_failure_is_consumed_only_by_an_executed_command(self):
        owner = self._setup_lamp()
        lamp = self.api(200, "devices", cookie=owner)[0]["items"][0]
        device_id = lamp["deviceId"]
        endpoint = f"simulation/devices/{device_id}/fault"
        self.assertEqual(self.api(200, endpoint, cookie=owner)[0]["delayMs"], 150)
        self.api(404, "simulation/devices/missing/fault", cookie=owner)
        self.api(200, endpoint, {"failNext": True, "delayMs": 20}, owner)
        command = f"devices/{device_id}/commands"
        data = {"requestId": "rejected", "capability": "power", "value": "not-a-boolean"}
        self.api(422, command, data, owner)
        self.assertTrue(self.api(200, endpoint, cookie=owner)[0]["failNext"])
        for index, status in enumerate(("failed", "succeeded")):
            key = f"fault-{index}"
            self.api(202, command, dict(data, requestId=key, value=True), owner)
            for _ in range(100):
                current = self.api(200, f"{command}/{key}", cookie=owner)[0]
                if current["status"] not in ("pending", "running"):
                    break
                time.sleep(.02)
            self.assertEqual(current["status"], status)
            self.assertEqual(self.api(200, endpoint, cookie=owner)[0],
                             {"deviceId": device_id, "failNext": False, "delayMs": 20})

    def test_room_automation_is_opt_in_versioned_and_private(self):
        owner = self._setup_lamp()
        second = self._setup_lamp(register=True)
        path = "env/rooms/r/automation"
        history = "env/rooms/r/history"
        sample = {"roomId": "r", "indoorTemperature": 26, "outdoorTemperature": 30,
                  "humidityPercent": 55, "illuminanceLux": 160, "occupied": True}
        first = self.api(201, "simulation/environment", sample, owner)[0]
        self.assertFalse(first["automation"]["enabled"])
        self.assertEqual(first["decisions"], [])
        self.api(404, "env/rooms/ghost/history", cookie=owner)
        self.api(422, history + "?limit=101", cookie=owner)
        for bad in ({"manualMinutes": 0}, {"dryAtPercent": 100}, {"enabled": "true"},
                    {"lightBelowLux": 0}, {"ownerId": "other"},
                    {"enabled": True, "drying": False, "lighting": False, "vacantOff": False}):
            self.api(422, path, bad, owner, "PUT")
        rules = dict(first["automation"], enabled=True, lightBelowLux=180)
        current = self.api(200, path, rules, owner, "PUT")[0]
        self.assertEqual(current["sampleId"], first["sampleId"])
        self.assertEqual(current["observedAt"], first["observedAt"])
        self.assertEqual(current["automation"]["version"], 1)
        self.assertEqual(current["lastRun"]["results"][0]["outcome"], "applied")
        self.api(409, path, rules, owner, "PUT")
        self.assertFalse(self.api(200, "env/latest", cookie=second)[0]["items"][0]["automation"]["enabled"])
        self.assertEqual(self.api(200, history, cookie=second)[0]["items"], [])
        for light, expected in [(180, True), (229, True), (230, False), (180, False), (179, True)]:
            self.api(201, "simulation/environment", dict(sample, illuminanceLux=light), owner)
            lamp = self.api(200, "devices", cookie=owner)[0]["items"][0]
            self.assertEqual(lamp["values"]["power"], expected)
        entries = self.api(200, history, cookie=owner)[0]["items"]
        self.assertEqual(len(entries), 6)
        self.assertEqual(entries[-1]["runs"][0]["trigger"], "settings")
        self.assertEqual(entries[0]["runs"][0]["settings"]["lightBelowLux"], 180)
        self.assertEqual(self.api(200, history + "?limit=1", cookie=owner)[0]["items"], entries[:1])
        self.api(200, path, dict(current["automation"], enabled=False), owner, "PUT")
        self.api(201, "simulation/environment", dict(sample, occupied=False), owner)
        self.assertTrue(self.api(200, "devices", cookie=owner)[0]["items"][0]["values"]["power"])

    def test_manual_hold_requires_confirmed_version_and_only_releases_own_device(self):
        owner = self._setup_lamp()
        other = self._setup_lamp(register=True)
        path = "env/rooms/r/automation"
        self.api(200, path, {"enabled": True, "manualMinutes": 1}, owner, "PUT")
        self.api(200, path, {"enabled": True}, other, "PUT")
        lamp = self.api(200, "devices", cookie=owner)[0]["items"][0]["deviceId"]
        resume = f"env/rooms/r/devices/{lamp}/resume"
        sample = {"roomId": "r", "indoorTemperature": 26, "outdoorTemperature": 30,
                  "humidityPercent": 55, "illuminanceLux": 20, "occupied": True}
        self.api(201, "simulation/environment", sample, owner)

        def off(key):
            endpoint = f"devices/{lamp}/commands"
            self.api(202, endpoint, {"requestId": key, "capability": "power", "value": False}, owner)
            for _ in range(80):
                if self.api(200, endpoint + "/" + key, cookie=owner)[0]["status"] == "succeeded":
                    return self.api(200, "env/latest", cookie=owner)[0]["items"][0]["holds"][0]
                time.sleep(.02)
            self.fail("手动关灯未确认")

        hold = off("first")
        blocked = self.api(201, "simulation/environment", sample, owner)[0]
        self.assertEqual(blocked["lastRun"]["results"][0]["outcome"], "manual")
        self.assertFalse(self.api(200, "devices", cookie=owner)[0]["items"][0]["values"]["power"])
        newer = off("second")
        self.api(409, resume, {"version": hold["version"]}, owner)
        self.api(409, resume, {"version": newer["version"]}, other)
        released = self.api(200, resume, {"version": newer["version"]}, owner)[0]
        self.assertEqual(released["holds"], [])
        self.assertEqual(released["lastRun"]["trigger"], "resume")
        self.assertEqual(released["lastRun"]["results"][0]["outcome"], "applied")
        self.assertTrue(self.api(200, "devices", cookie=owner)[0]["items"][0]["values"]["power"])
        self.api(409, resume, {"version": newer["version"]}, owner)
        self.assertEqual(len(self.api(200, "env/rooms/r/history", cookie=owner)[0]["items"][0]["runs"]), 2)

    def test_light_keeps_user_state_when_readings_missing_or_device_offline(self):
        owner = self._setup_lamp()
        lamp = self.api(200, "devices", cookie=owner)[0]["items"][0]["deviceId"]
        self.api(200, "env/rooms/r/automation", {"enabled": True}, owner, "PUT")
        sample = {"roomId": "r", "indoorTemperature": 26, "outdoorTemperature": 30,
                  "humidityPercent": 55, "illuminanceLux": 20, "occupied": True}

        def run(**changes):
            response = self.api(201, "simulation/environment", dict(sample, **changes), owner)[0]
            return response["lastRun"]["results"][0]

        self.assertEqual(run(occupied=None)["outcome"], "kept")
        self.assertEqual(run(illuminanceLux=None)["outcome"], "kept")
        self.api(200, f"simulation/devices/{lamp}/fault", {"delayMs": 0, "failNext": True}, owner)
        self.assertEqual(run()["outcome"], "failed")
        self.assertEqual(run()["outcome"], "applied")
        self.assertEqual(run()["outcome"], "kept")
        self.api(200, f"simulation/devices/{lamp}/online", {"online": False}, owner)
        self.assertEqual(run(occupied=False)["outcome"], "skipped")
        self.api(200, f"simulation/devices/{lamp}/online", {"online": True}, owner)
        self.assertEqual(run(occupied=False)["outcome"], "applied")

    def test_simulation_opt_in_and_lighting_rules(self):
        owner = self._setup_lamp()
        sample = {"roomId": "r", "indoorTemperature": 26, "outdoorTemperature": 29,
                  "humidityPercent": 50, "illuminanceLux": 80, "occupied": True}

        def power():
            return self.api(200, "devices", cookie=owner)[0]["items"][0]["values"]["power"]

        self.api(422, "simulation/environment", dict(sample, illuminanceLux=-2), owner)
        self.api(201, "simulation/environment", sample, owner)
        self.assertFalse(power())
        result, _ = self.api(201, "simulation/environment", dict(sample, adaptive=True), owner)
        self.assertTrue(power())
        self.assertIn("开灯", result["decisions"][0])
        self.api(201, "simulation/environment", dict(sample, adaptive=True, occupied=False), owner)
        self.assertFalse(power())
        latest = self.api(200, "env/latest", cookie=owner)[0]["items"][0]
        self.assertEqual(latest["illuminanceLux"], 80)
        self.assertFalse(latest["occupied"])
        self.assertIn("房间无人", latest["decisions"][0])

    def test_socket_follows_session_and_workspace_events(self):
        _, owner = self.api(201, "auth/setup", self.admin)
        with self.assertRaises(InvalidStatus):
            with connect(self.ws):
                self.fail("anonymous socket accepted")
        with connect(self.ws, origin="http://" + self.host, additional_headers={"Cookie": owner}) as ws:
            self.api(201, "home", {}, owner)
            message = json.loads(ws.recv(timeout=4))
            self.assertEqual(message["type"], "workspace.changed")
            self.assertEqual(message["data"]["scope"], "layout")
            self.api(204, "auth/logout", {}, owner)
            _, fresh = self.api(200, "auth/login", self.admin)
            self.api(201, "device-types", {
                "name": "新开关", "capabilities": [
                    {"key": "power", "valueType": "boolean", "writable": True, "defaultValue": False}
                ],
            }, fresh)
            with self.assertRaises(ConnectionClosed):
                ws.recv(timeout=4)
            self.assertEqual(ws.close_code, 4401)
