import asyncio
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

import httpx
from PIL import Image, PngImagePlugin

from app.application.vision import RecognizeLayout, parse_candidates
from app.domain.vision import VisionError, VisionInput
from app.integrations.local_photo import LocalPhoto, candidates, checked_bytes
from app.integrations.vision import BAILIAN, ChatVision, MAX_REPLY_BYTES, OPENAI, providers
from app.main import create_app


def image(size=(240, 160)):
    sample = BytesIO()
    tags = PngImagePlugin.PngInfo()
    tags.add_text("note", "private-test-metadata")
    Image.new("RGB", size, "white").save(sample, "PNG", pnginfo=tags)
    return base64.b64encode(sample.getvalue()).decode("ascii")


ROOM = {"name": "主卧", "roomType": "bedroom", "confidence": .9,
        "outline": [[0, 0], [500, 0], [500, 1000], [0, 1000]],
        "furniture": [{"name": "床", "kind": "bed", "center": [450, 500], "rotation": 90, "confidence": .82}]}


def reply():
    result = json.dumps({"rooms": [ROOM]})
    return httpx.Response(200, json={"choices": [{"message": {"content": "```json\n" + result + "\n```"}}]})


class VisionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.key = secrets.token_urlsafe(20)
        self.data = VisionInput(mode="floorplan", baseUrl=OPENAI, apiKey=self.key, image=image(), model="test-model")

    async def test_request_is_sanitized_and_geometry_is_validated(self):
        requests = []

        def serve(request):
            requests.append(request)
            return reply()

        vision = RecognizeLayout(ChatVision(providers(), httpx.MockTransport(serve)), LocalPhoto(Path(".")))
        result = await vision.execute(self.data)
        self.assertEqual(result.rooms[0].furniture[0].rotation, 90)
        self.assertEqual(result.rooms[0].outline[1], (500, 0))
        self.assertNotIn(self.key, repr(self.data))
        request, = requests
        self.assertEqual(str(request.url), OPENAI + "/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer " + self.key)
        self.assertNotIn(self.key.encode(), request.content)
        payload = json.loads(request.content)
        data_url = payload["messages"][1]["content"][0]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
        raw = base64.b64decode(data_url.split(",")[1])
        self.assertNotIn(b"private-test-metadata", raw)
        self.assertEqual(Image.open(BytesIO(raw)).size, (240, 160))

    async def test_photo_has_one_adjustable_rectangle_and_skips_bad_objects(self):
        bad = {"name": "异常家具", "center": [1001, 5]}
        first = dict(ROOM, outline=[], furniture=ROOM["furniture"] + [bad], id="external", deviceId="d")
        result = parse_candidates(json.dumps({"rooms": [first, ROOM]}), photo=True)
        self.assertEqual(len(result.rooms), 1)
        self.assertEqual(result.rooms[0].outline[1], (1000, 0))
        self.assertEqual(len(result.rooms[0].furniture), 1)
        self.assertEqual(result.skipped, 2)
        self.assertNotIn("deviceId", result.model_dump_json())

    async def test_only_allowed_destinations_and_valid_images_reach_the_adapter(self):
        requests = []
        with patch.dict(os.environ, {"SMART_HOME_VISION_BASE_URLS": "http://127.0.0.1:4012/v1"}):
            service = ChatVision(providers(), httpx.MockTransport(lambda request: requests.append(request) or reply()))
        for address in ["http://127.0.0.1:4013/v1", OPENAI + "?forward", BAILIAN.replace("{workspace}", "a.b")]:
            with self.assertRaises(VisionError):
                await service.recognize(self.data.model_copy(update={"baseUrl": address}))
        for encoded in [image((2000, 33)), base64.b64encode(b"invalid image").decode(), "https://example.org/no-image"]:
            with self.assertRaises(VisionError):
                await service.recognize(self.data.model_copy(update={"image": encoded}))
        self.assertEqual(requests, [])
        for address in ["http://127.0.0.1:4012/v1", BAILIAN.replace("{workspace}", "ws-test")]:
            await service.recognize(self.data.model_copy(update={"baseUrl": address}))
        self.assertEqual(len(requests), 2)

    async def test_no_redirect_or_error_echo(self):
        for status, code in [(302, "VISION_UNAVAILABLE"), (401, "VISION_AUTH"), (429, "VISION_LIMIT"),
                             (200, "INVALID_VISION_REPLY"), (500, "VISION_UNAVAILABLE")]:
            def serve(request):
                return httpx.Response(status, text=self.key, headers={"Location": "https://example.org"})

            with self.assertRaises(VisionError) as raised:
                await ChatVision(providers(), httpx.MockTransport(serve)).recognize(self.data)
            self.assertEqual(raised.exception.code, code)
            self.assertNotIn(self.key, str(raised.exception))
        def oversized(request):
            return httpx.Response(200, content=b"x" * (MAX_REPLY_BYTES + 1))
        with self.assertRaises(VisionError) as large:
            await ChatVision(providers(), httpx.MockTransport(oversized)).recognize(self.data)
        self.assertEqual(large.exception.code, "VISION_REPLY_LIMIT")

    async def test_invalid_or_crossing_polygons_do_not_override_valid_ones(self):
        bad = dict(ROOM, outline=[[0, 0], [700, 900], [0, 900], [700, 0]])
        mixed = parse_candidates(json.dumps({"rooms": [bad, None, ROOM]}), photo=False)
        self.assertEqual(mixed.skipped, 2)
        self.assertEqual(len(mixed.rooms), 1)
        for text in ["not json", "[]", '{}', '{"rooms":[]}', json.dumps({"rooms": [bad]})]:
            with self.assertRaises(VisionError):
                parse_candidates(text, photo=False)

    def test_local_labels_exclude_background_and_deduplicate_physical_items(self):
        self.assertEqual(candidates([(.1, 65, [.5] * 4)])["rooms"], [])
        seen = candidates([(.9, 63, [.2, .5, .25, .4]), (.86, 63, [.21, .5, .26, .4]),
                           (.81, 72, [.8, .4, .12, .22]), (.7, 15, [.5] * 4)])
        room = parse_candidates(json.dumps(seen), photo=True).rooms[0]
        self.assertEqual(room.roomType, "living")
        self.assertEqual([i.kind for i in room.furniture], ["sofa", "tv"])
        self.assertEqual([i.rotation for i in room.furniture], [270, 90])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "file"
            path.write_bytes(b"invalid")
            with self.assertRaises(VisionError):
                checked_bytes(path)

    async def test_model_download_retries_truncation_verifies_hash_and_keeps_no_temporary_copy(self):
        calls = []
        weights = b"test-validated-model"

        def serve(request):
            calls.append(request.headers.get("range"))
            if len(calls) == 1:
                return httpx.Response(200, content=weights[:4])
            return httpx.Response(206, content=weights[4:], headers={
                "Content-Range": f"bytes 4-{len(weights) - 1}/{len(weights)}",
            })

        with tempfile.TemporaryDirectory() as directory, \
             patch("app.integrations.local_photo.MODEL_HASH", hashlib.sha256(weights).hexdigest()), \
             patch("app.integrations.local_photo.MODEL_BYTES", len(weights)):
            photo = LocalPhoto(Path(directory), httpx.MockTransport(serve))
            photo.path.write_bytes(b"!" * len(weights))
            self.assertFalse(photo.ready)
            await photo.prepare()
            self.assertTrue(photo.ready)
            self.assertEqual(calls, [None, "bytes=4-"])
            self.assertEqual(photo.progress, 100)
            self.assertEqual(photo.path.read_bytes(), weights)
            photo.transport = httpx.MockTransport(lambda _: httpx.Response(200, content=b"?" * len(weights)))
            with self.assertRaises(VisionError):
                await photo.prepare()
            self.assertTrue(photo.ready)
            self.assertFalse(photo.downloading)
            self.assertEqual(list(Path(directory).glob("*.part")), [])

    async def test_http_auth_body_limits_and_no_implicit_home_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Path(directory) / "test.sqlite3")
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 5010)), base_url="http://127.0.0.1"
            ) as client:
                url = "/api/vision/recognize"
                self.assertEqual((await client.post(url, json={})).status_code, 401)
                self.assertEqual((await client.get("/api/vision/providers")).status_code, 401)
                credentials = {"username": "test", "password": secrets.token_urlsafe(16)}
                remote = {"host": "test"}
                self.assertEqual((await client.post("/api/auth/setup", headers=remote, json=credentials)).status_code, 403)
                login = await client.post("/api/auth/setup", json=credentials)
                self.assertEqual(login.status_code, 201)
                self.assertEqual((await client.get("/api/vision/providers")).status_code, 200)
                local = await client.get("/api/vision/local-model")
                self.assertTrue(local.json()["canPrepare"])
                state = await client.get("/api/vision/local-model", headers=remote)
                self.assertFalse(state.json()["ready"])
                self.assertFalse(state.json()["canPrepare"])
                self.assertEqual((await client.post("/api/vision/local-model", headers=remote)).status_code, 403)
                data = {**self.data.model_dump(), "apiKey": self.key}
                invalid = await client.post(url, json=dict(data, model="\n"))
                self.assertEqual(invalid.status_code, 422)
                self.assertNotIn(self.key, invalid.text)
                self.assertEqual((await client.post(url, json=dict(data, image="a" * 3_600_001))).status_code, 413)
                called = asyncio.Event()
                release = asyncio.Event()

                async def recognize(*args):
                    called.set()
                    await release.wait()
                    return json.dumps({"rooms": [ROOM]})

                with patch.object(ChatVision, "recognize", recognize):
                    first = asyncio.create_task(client.post(url, json=data))
                    await asyncio.wait_for(called.wait(), 3)
                    try:
                        self.assertEqual((await client.post(url, json=data)).status_code, 429)
                    finally:
                        release.set()
                    response = await first
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["rooms"][0]["name"], "主卧")
                    self.assertNotIn(self.key, response.text)
                self.assertEqual((await client.get("/api/home")).status_code, 404)
