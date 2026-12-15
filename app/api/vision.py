from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.api.auth import require_admin
from app.application.vision import RecognizeLayout
from app.domain.accounts import Principal
from app.domain.vision import VisionError, VisionInput, VisionProvider, VisionResult

MAX_BODY = 3_600_000


async def vision_error(_: Request, error: VisionError) -> JSONResponse:
    return JSONResponse(status_code=error.status, content={"code": error.code, "message": str(error)})


def build_vision_router(service: RecognizeLayout, options: list[VisionProvider]) -> APIRouter:
    router = APIRouter(prefix="/vision", tags=["拍照画房"])
    active: set[str] = set()

    @router.get("/providers", dependencies=[Depends(require_admin)])
    def list_providers() -> list[VisionProvider]:
        return options

    def local_status(request: Request) -> dict[str, bool | int]:
        return {
            "ready": service.local.ready, "downloading": service.local.downloading,
            "progress": service.local.progress,
            "canPrepare": bool(request.client and request.client.host in {"127.0.0.1", "::1"}
                               and request.url.hostname in {"127.0.0.1", "::1", "localhost"}),
        }

    @router.get("/local-model", dependencies=[Depends(require_admin)])
    def get_local_status(request: Request) -> dict[str, bool | int]:
        return local_status(request)

    @router.post("/local-model", dependencies=[Depends(require_admin)])
    async def prepare_local_model(request: Request) -> dict[str, bool | int]:
        if not local_status(request)["canPrepare"]:
            raise VisionError("LOCAL_ONLY", "模型首次下载请在运行服务的电脑上完成。", 403)
        if not service.local.ready:
            await service.local.prepare()
        return local_status(request)

    @router.post("/recognize", openapi_extra={"requestBody": {
        "required": True, "content": {"application/json": {"schema": VisionInput.model_json_schema()}},
    }})
    async def recognize(request: Request, user: Principal = Depends(require_admin)) -> VisionResult:
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            raise VisionError("INVALID_CONTENT", "请选择图片后再识别。", 415)
        if user.id in active or len(active) >= 4:
            raise VisionError("VISION_BUSY", "还有识图请求在处理中，请稍后再试。", 429)
        active.add(user.id)
        try:
            # 在读取请求体之前先认证，流式限制大小，避免校验错误包含密钥或照片。
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY:
                    raise VisionError("IMAGE_TOO_LARGE", "图片过大，请裁剪后再试。", 413)
                body.extend(chunk)
            try:
                data = VisionInput.model_validate_json(body)
            except ValidationError:
                raise VisionError("INVALID_VISION_INPUT", "请检查图片、模型名称和识图设置。") from None
            return await service.execute(data)
        finally:
            active.discard(user.id)

    return router
