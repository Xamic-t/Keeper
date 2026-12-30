"""认证路由：登录 / 登出 / 当前用户 / 改密码。

路由只做三件事：接参数、调 service、包响应。业务判断一律在 services/auth.py。
对应文档：specs/01-auth.md 5.3
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.core.ratelimit import login_limiter
from app.core.response import DataResponse, ok
from app.core.security import create_session_token, generate_csrf_token
from app.deps import CurrentUser, get_current_user, get_raw_session, get_session, require_csrf
from app.models.user import User
from app.services import auth as auth_service
from app.services import harness
from app.services import invite as invite_service

router = APIRouter(prefix="/auth", tags=["auth"])


# ---------- 请求 / 响应模型（接口契约跟路由走，见 ARCHITECTURE 11.3.1） ----------


class LoginRequest(BaseModel):
    """登录入参。username 允许填用户名 / 手机号 / 邮箱，不校验格式。"""

    username: str = Field(min_length=1, max_length=100, description="用户名 / 手机号 / 邮箱")
    password: str = Field(min_length=1, max_length=128)
    issue_bearer: bool = Field(default=False, description="原生移动端按需请求 Bearer 会话令牌")


class InviteRegisterRequest(BaseModel):
    """凭一次性邀请码自助注册入参。"""

    invite_code: str = Field(min_length=4, max_length=32, description="一次性邀请码")
    username: str = Field(min_length=1, max_length=100, description="用户名 / 手机号 / 邮箱")
    password: str = Field(min_length=8, max_length=128, description="登录密码 8-128 位")
    display_name: str | None = Field(default=None, max_length=100)
    issue_bearer: bool = Field(default=False, description="原生移动端按需请求 Bearer 会话令牌")


class UserOut(BaseModel):
    """返回给前端的账号信息。不含任何密码痕迹。"""

    id: int
    username: str
    display_name: str | None = None
    role: str


class LoginData(BaseModel):
    """登录成功的数据体。Web 用 csrf_token + Cookie；移动端按需返回 access_token。"""

    user: UserOut
    csrf_token: str
    access_token: str | None = None
    token_type: str | None = None


class MeData(BaseModel):
    """当前用户。字段与登录返回的 user 一致，前端只维护一套。"""

    id: int
    username: str
    display_name: str | None = None
    role: str


class PlainOk(BaseModel):
    """无数据体的成功响应（登出、改密码）。"""

    ok: bool


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128, description="新密码 8-128 位")


def _user_out(user: User) -> UserOut:
    """把库里的 User 转成对外模型。id 不该为空——为空说明数据坏了。"""
    if user.id is None:
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "登录状态异常",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    return UserOut(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        role=user.role,
    )


def _set_auth_cookies(response: Response, session_token: str, csrf_token: str) -> None:
    """种 session（httpOnly，XSS 偷不走）+ csrf（可读，前端放请求头）。"""
    for key, value, http_only in (
        ("session", session_token, True),
        ("csrf", csrf_token, False),
    ):
        response.set_cookie(
            key=key,
            value=value,
            httponly=http_only,
            # 默认仅 prod 加 Secure；备案前纯 http://IP 过渡期可显式设 COOKIE_SECURE=false
            secure=settings.effective_cookie_secure,
            samesite="lax",
            max_age=settings.session_max_age,
            path="/",
        )


def _wants_bearer(request: Request, issue_bearer: bool) -> bool:
    return issue_bearer or request.headers.get("x-client-platform", "").strip().lower() == "mobile"


def _issue_session(
    request: Request, response: Response, user: User, *, issue_bearer: bool
) -> dict[str, Any]:
    """统一签发 Web Cookie，按需附带移动端 Bearer access_token 并触发 Harness 预热。"""
    user_out = _user_out(user)
    session_token = create_session_token(user_out.id)
    csrf_token = generate_csrf_token()
    _set_auth_cookies(response, session_token, csrf_token)
    harness.schedule_prewarm(user_out.id)
    if _wants_bearer(request, issue_bearer):
        return ok(
            LoginData(
                user=user_out,
                csrf_token=csrf_token,
                access_token=session_token,
                token_type="bearer",
            )
        )
    return ok(LoginData(user=user_out, csrf_token=csrf_token))


async def _enforce_login_rate_limit(request: Request) -> str:
    client_ip = request.client.host if request.client else "unknown"
    allowed, retry_after = await login_limiter.check_persistent(client_ip)
    if not allowed:
        raise AppError(
            ErrorCode.RATE_LIMITED,
            "尝试太频繁，请稍后再试",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"retry_after": retry_after},
        )
    return client_ip


# ---------- 路由 ----------


@router.post(
    "/login",
    response_model=DataResponse[LoginData],
    summary="登录",
    status_code=status.HTTP_200_OK,
)
async def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
) -> dict[str, Any]:
    """校验账号密码，签发 session（httpOnly）+ csrf（可读）cookie，移动端按需返回 access_token。"""
    client_ip = await _enforce_login_rate_limit(request)
    user = await auth_service.authenticate(session, payload.username, payload.password)
    await login_limiter.reset_persistent(client_ip)
    return _issue_session(request, response, user, issue_bearer=payload.issue_bearer)


@router.post(
    "/register",
    response_model=DataResponse[LoginData],
    summary="凭一次性邀请码自助注册",
    status_code=status.HTTP_201_CREATED,
)
async def register_with_invite(
    request: Request,
    payload: InviteRegisterRequest,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
) -> dict[str, Any]:
    """核销一次性邀请码并创建普通账号，自动激活对应套餐配额与登录态。"""
    client_ip = await _enforce_login_rate_limit(request)
    user, _tier = await invite_service.register_with_invite(
        session,
        invite_code=payload.invite_code,
        username=payload.username,
        password=payload.password,
        display_name=payload.display_name,
    )
    await login_limiter.reset_persistent(client_ip)
    return _issue_session(request, response, user, issue_bearer=payload.issue_bearer)


@router.post("/logout", response_model=DataResponse[PlainOk], summary="登出")
async def logout(response: Response) -> dict[str, Any]:
    """清掉两个 cookie。未登录调用也返回成功（幂等）。"""
    response.delete_cookie("session", path="/")
    response.delete_cookie("csrf", path="/")
    return ok(PlainOk(ok=True))


@router.get("/me", response_model=DataResponse[MeData], summary="当前登录用户")
async def me(user: Annotated[CurrentUser, Depends(get_current_user)]) -> dict[str, Any]:
    """前端启动时用它校验登录态。不查库——认证时已经查过了。"""
    return ok(
        MeData(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            role=user.role,
        )
    )


@router.post(
    "/password",
    response_model=DataResponse[PlainOk],
    summary="改密码",
    dependencies=[Depends(require_csrf)],
)
async def change_password(
    payload: ChangePasswordRequest,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """验旧密码 → 写新密码。V1 不踢其他设备（没有会话表）。"""
    await auth_service.change_password(
        session,
        user_id=user.id,
        old_password=payload.old_password,
        new_password=payload.new_password,
    )
    return ok(PlainOk(ok=True))
