from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.requests import HTTPConnection

from app.application.accounts import Accounts, LIFETIME
from app.domain.accounts import AccessError, Principal

COOKIE = "smart_home_session"


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=40)]
    password: str = Field(min_length=1, max_length=256, repr=False)


async def access_error(_: Request, exc: AccessError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": str(exc)})


def same_origin(connection: HTTPConnection) -> bool:
    origin = connection.headers.get("origin")
    scheme = "https" if connection.url.scheme in ("https", "wss") else "http"
    if connection.headers.get("sec-fetch-site") == "cross-site":
        return False
    return origin is None or origin == f"{scheme}://{connection.url.netloc}"


def is_local(request: Request) -> bool:
    return bool(request.client and request.client.host in {"127.0.0.1", "::1"}
                and request.url.hostname in {"127.0.0.1", "::1", "localhost"})


def check_origin(request: Request) -> None:
    if request.method not in ("HEAD", "GET") and not same_origin(request):
        raise AccessError("INVALID_ORIGIN", "请从本应用发起操作", 403)


def require_user(request: Request) -> Principal:
    check_origin(request)
    accounts: Accounts = request.app.state.accounts
    user = accounts.user(request.cookies.get(COOKIE))
    if user is None:
        raise AccessError("NOT_SIGNED_IN", "登录已失效，请重新登录")
    expected = request.headers.get("X-Account-Id")
    if expected is not None and expected != user.id:
        raise AccessError("ACCOUNT_CHANGED", "当前账号已切换，请重新登录")
    request.state.user = user
    return user


def require_admin(user: Principal = Depends(require_user)) -> Principal:
    if user.role != "admin":
        raise AccessError("ADMIN_REQUIRED", "当前账号没有操作权限", 403)
    return user


def build_auth_router(accounts: Accounts) -> APIRouter:
    router = APIRouter(prefix="/auth", tags=["账号"], dependencies=[Depends(check_origin)])

    def sign_in(user: Principal, request: Request, response: Response) -> Principal:
        accounts.logout(request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, accounts.issue(user), httponly=True, samesite="strict",
                            max_age=LIFETIME, secure=request.url.scheme == "https", path="/")
        response.headers["Cache-Control"] = "no-store"
        return user

    @router.get("/me")
    def me(request: Request, response: Response) -> Principal:
        response.headers["Cache-Control"] = "no-store"
        if accounts.repository.needs_setup():
            raise AccessError("SETUP_REQUIRED", "请在本机创建首个账号")
        return require_user(request)

    @router.post("/setup", status_code=201)
    def setup(data: Credentials, request: Request, response: Response) -> Principal:
        if not is_local(request):
            raise AccessError("LOCAL_ONLY", "首次配置请在服务所在设备完成", 403)
        user = accounts.create(data.username, data.password, first_admin=True)
        return sign_in(user, request, response)

    @router.post("/login")
    def login(data: Credentials, request: Request, response: Response) -> Principal:
        return sign_in(accounts.login(data.username, data.password), request, response)

    @router.post("/register", status_code=201)
    def register(data: Credentials, request: Request, response: Response) -> Principal:
        return sign_in(accounts.create(data.username, data.password), request, response)

    @router.post("/logout", status_code=204)
    def logout(request: Request, response: Response) -> None:
        if "X-Account-Id" in request.headers:
            require_user(request)
        accounts.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict",
                               secure=request.url.scheme == "https")

    return router
