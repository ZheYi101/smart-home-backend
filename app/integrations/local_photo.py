"""可选本地照片识别。仅用户主动准备模型时联网，推理不访问第三方。"""
import asyncio
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from app.domain.vision import VisionError, VisionInput
from app.integrations.vision import read_image

# Xenova/yolos-tiny，权重的来源、许可和手动安装方法见 README。
MODEL_URL = "https://huggingface.co/Xenova/yolos-tiny/resolve/main/onnx/model.onnx"
MODEL_HASH = "0dbdd37573fb6b6ed836aa980ab729c81b659deec900799f37b6a09a57762e88"
MODEL_BYTES = 26_227_993
MODEL_NAME = "yolos-tiny-" + MODEL_HASH[:10] + ".onnx"

# COCO 标签只用来提出候选；是否存在合适的物品模板由用户自己的模板库决定。
OBJECTS = {
    62: ("椅子", "chair"), 63: ("沙发", "sofa"), 64: ("盆栽", "plant"), 65: ("床", "bed"),
    67: ("餐桌", "table"), 70: ("马桶", "toilet"), 72: ("电视", "tv"), 73: ("笔记本电脑", "other"),
    78: ("微波炉", "other"), 79: ("烤箱", "other"), 81: ("水槽", "other"), 82: ("冰箱", "fridge"),
}
ROOMS = [
    ({70}, "卫生间", "bathroom"), ({65}, "卧室", "bedroom"), ({78, 79, 82}, "厨房", "kitchen"),
    ({63, 72}, "客厅", "living"), ({73}, "书房", "study"), ({67}, "餐厅", "other"),
]


def candidates(detections: list[tuple[float, int, list[float]]]) -> dict:
    furniture, accepted = [], []
    for score, label, box in sorted(detections, reverse=True):
        if label not in OBJECTS or score < .60:
            continue
        x, y, width, depth = box
        if any(label == seen and abs(x - sx) < min(width, sw) * .45
               and abs(y - sy) < min(depth, sd) * .45 for seen, (sx, sy, sw, sd) in accepted):
            continue
        accepted.append((label, box))
        name, kind = OBJECTS[label]
        # 单张透视照片不具备绝对尺度。用可见物体的落脚位置给出粗略的俯视位置。
        # 画面中线附近通常是远端。靠侧墙的沙发、电视朝向室内，预览里可修改方向。
        ground = min(.94, max(.06, (y + depth / 2 - .46) * 1.82))
        sideways = kind in {"sofa", "tv"} and width < depth * .85
        if kind in {"plant", "fridge", "tv"} and ground < .48 and not sideways:
            ground = .075
        furniture.append({
            "name": name, "kind": kind, "confidence": round(score, 3),
            "center": [max(0, min(1000, round(x * 1000))), round(ground * 1000)],
            "rotation": (270 if x < .5 else 90) if sideways else 0,
        })
        if len(furniture) == 16:
            break
    if not furniture:
        return {"rooms": []}
    labels = {label for label, _ in accepted}
    name, kind = next(((name, kind) for keys, name, kind in ROOMS if keys & labels), ("房间", "other"))
    return {"rooms": [{"name": name, "roomType": kind, "confidence": .6 if kind == "other" else .8,
                       "furniture": furniture}]}


def checked_bytes(path: Path) -> bytes:
    if not path.is_file() or path.stat().st_size != MODEL_BYTES:
        raise VisionError("MODEL_MISSING", "请先准备本地识图模型。", 409)
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != MODEL_HASH:
        raise VisionError("MODEL_INVALID", "本地模型校验未通过，请重新准备。", 409)
    return content


class LocalPhoto:
    def __init__(self, directory: Path, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport
        self.path = directory / MODEL_NAME
        self._session = None
        self._lock = asyncio.Lock()
        self.downloading = False
        self.progress = 0
        self._verified = None

    @property
    def ready(self):
        if self._session is not None:
            return True
        try:
            stamp = self.path.stat()
            marker = (stamp.st_size, stamp.st_mtime_ns, stamp.st_ino)
            if self._verified != marker:
                checked_bytes(self.path)
                self._verified = marker
            return True
        except (OSError, VisionError):
            return False

    async def prepare(self):
        if self.downloading:
            raise VisionError("MODEL_BUSY", "本地模型正在准备，请稍后再试。", 409)
        self.downloading = True
        self.progress = 0
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            async with httpx.AsyncClient(timeout=45, follow_redirects=True, trust_env=False,
                                         transport=self.transport) as client, asyncio.timeout(420):
                with NamedTemporaryFile(dir=self.path.parent, suffix=".part", delete=False) as file:
                    temporary = Path(file.name)
                    for attempt in range(3):
                        try:
                            headers = {"Accept-Encoding": "identity"}
                            if file.tell():
                                headers["Range"] = f"bytes={file.tell()}-"
                            async with client.stream("GET", MODEL_URL, headers=headers) as response:
                                response.raise_for_status()
                                if response.status_code == 206:
                                    if not response.headers.get("Content-Range", "").startswith(f"bytes {file.tell()}-"):
                                        raise VisionError("MODEL_INVALID", "模型下载中断，请重试。", 502)
                                else:
                                    file.seek(0)
                                    file.truncate()
                                async for chunk in response.aiter_bytes():
                                    if file.tell() + len(chunk) > MODEL_BYTES:
                                        raise VisionError("MODEL_INVALID", "模型文件大小不符，已取消安装。", 502)
                                    file.write(chunk)
                                    self.progress = min(99, file.tell() * 100 // MODEL_BYTES)
                        except httpx.TransportError:
                            if attempt == 2:
                                raise
                        if file.tell() == MODEL_BYTES:
                            break
                    if file.tell() != MODEL_BYTES:
                        raise VisionError("MODEL_DOWNLOAD", "模型下载不完整，请重试或离线安装。", 502)
            await asyncio.to_thread(checked_bytes, temporary)
            temporary.replace(self.path)
            self.progress = 100
        except (OSError, httpx.HTTPError, TimeoutError):
            raise VisionError("MODEL_DOWNLOAD", "模型下载失败，可重试或按项目说明离线安装。", 502) from None
        finally:
            self.downloading = False
            if temporary:
                temporary.unlink(missing_ok=True)

    async def recognize(self, data: VisionInput) -> str:
        if data.mode != "photo" or data.baseUrl or data.apiKey.get_secret_value() or data.model != "yolos-tiny":
            raise VisionError("LOCAL_PHOTO_ONLY", "本地照片识别只接受室内照片，无需密钥或服务地址。")
        async with self._lock:
            return await asyncio.to_thread(self._predict, data.image)

    def _predict(self, encoded: str) -> str:
        # 按需载入，常规户型与设备请求不初始化模型。
        from PIL import Image
        import numpy as np

        image = read_image(encoded)
        if self._session is None:
            model = checked_bytes(self.path)
            try:
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = 3
                self._session = ort.InferenceSession(model, sess_options=options, providers=["CPUExecutionProvider"])
            except (ImportError, RuntimeError, OSError):
                raise VisionError("MODEL_RUNTIME", "本机暂时无法运行识图模型，请检查依赖或使用 AI 服务。", 503) from None
        w, h = image.size
        ratio = min(512 / min(w, h), 1333 / max(w, h))
        size = tuple(max(16, round(side * ratio / 16) * 16) for side in (w, h))
        pixels = np.asarray(image.resize(size, Image.Resampling.BILINEAR), dtype=np.float32)
        rgb = (pixels / 255 - [.485, .456, .406]) / [.229, .224, .225]
        batch = rgb.transpose(2, 0, 1)[None].astype(np.float32)
        logits, boxes = self._session.run(["logits", "pred_boxes"], {"pixel_values": batch})
        prob = np.exp(logits[0] - logits[0].max(axis=-1, keepdims=True))
        # 最后一列是背景，参与归一化，但不能作为家具类别。
        scores = (prob / prob.sum(axis=-1, keepdims=True))[:, :-1]
        seen = [(float(row.max()), int(row.argmax()), box.tolist()) for row, box in zip(scores, boxes[0])]
        return json.dumps(candidates(seen), ensure_ascii=False)
