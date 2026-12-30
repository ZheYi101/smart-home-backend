"""手动运行 python -m tests.benchmark_room。独立临时库，仅测本机接口，不含浏览器绘制。"""
from collections import Counter
import json
from statistics import median
from time import perf_counter

from websockets.sync.client import connect

from tests.test_access import AccessTest


def command_latency(t: AccessTest):
    owner = t._setup_lamp()
    lamp = t.api(200, "devices", cookie=owner)[0]["items"][0]
    device = lamp["deviceId"]
    times = []
    with connect(t.ws, additional_headers={"Cookie": owner}) as ws:
        ws.recv(timeout=5)
        for i in range(20):
            request = f"sample-{i}"
            payload = {"requestId": request, "capability": "power", "value": i % 2 == 0}
            start = perf_counter()
            t.api(202, f"devices/{device}/commands", payload, owner)
            observed = False
            while True:
                msg = json.loads(ws.recv(timeout=5))
                data = msg["data"]
                if msg["type"] == "device.state" and data["deviceId"] == device:
                    observed = data["values"]["power"] == payload["value"]
                if msg["type"] == "device.command" and data["requestId"] == request and data["status"] != "running":
                    t.assertEqual(data["status"], "succeeded")
                    t.assertTrue(observed)
                    break
            times.append((perf_counter() - start) * 1000)
    print(f"20 commands (HTTP to WebSocket), ms: median {median(times):.0f}, p95 {sorted(times)[18]:.0f}, max {max(times):.0f}")


def room_latency(t: AccessTest):
    _, owner = t.api(201, "auth/setup", t.admin)
    t.api(201, "home", {}, owner)
    for count in (1, 8, 50):
        floor = t.api(200, "home", cookie=owner)[0]["floors"][0]
        layout = {
            "revision": floor["revision"], "homeRevision": floor["homeRevision"],
            "rooms": [{"id": "r", "name": "Room", "vertices": floor["boundary"],
                       "floorOffsetCm": 0, "ceilingHeightCm": 280}],
            "items": [
                {"id": f"z{i}", "itemTypeId": "builtin.lamp", "name": f"lamp{i}",
                 "anchorType": "floor", "roomId": "r",
                 "dimensions": {"widthCm": 30, "depthCm": 30, "heightCm": 140},
                 "position": {"xCm": 60 + i % 10 * 60, "yCm": 60 + i // 10 * 60, "zCm": 70}}
                for i in range(count)
            ],
        }
        t.api(200, f"floors/{floor['id']}/layout", layout, owner, "PUT")
        if count == 1:
            t.api(200, "env/rooms/r/automation", {"enabled": True}, owner, "PUT")
        durations = []
        for lux, expected in [(380, "kept"), (45, "applied"), (45, "kept"), (380, "applied")]:
            sample = {"roomId": "r", "indoorTemperature": 26, "outdoorTemperature": 30,
                      "humidityPercent": 55, "illuminanceLux": lux, "occupied": True}
            start = perf_counter()
            result = t.api(201, "simulation/environment", sample, owner)[0]
            durations.append(round((perf_counter() - start) * 1000))
            t.assertEqual(Counter(d["outcome"] for d in result["lastRun"]["results"]), {expected: count})
        print(f"{count} lights (keep, on, repeat, off), ms: {durations}")


if __name__ == "__main__":
    for benchmark in (command_latency, room_latency):
        fixture = AccessTest()
        try:
            fixture.setUp()
            benchmark(fixture)
        finally:
            fixture.doCleanups()
