"""Batch M5 路由：PC 同步设备治理（登录+CSRF）与最小权限同步网关（X-Sync-Token）。

对应文档：docs/07 §5.1、docs/ARCHITECTURE.md §16.2、specs/14-pc-sync.md

安全边界：
  · `sync_context` 仅挂载在 `GET /api/sync/whitelist`、`POST /api/sync/messages`
    与 `POST /api/sync/ingest-quick`；
  · 绝不可用于任何 `/api/persons` / `/api/facts` / `/api/ledger` 等业务路由（全 401）；
  · 所有路由函数严格 ≤ 30 行、零直接 session 查询。
"""

import json
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, Request, status
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.db import scoped_session
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.sync_device import SyncDevice
from app.services import chat_export_parser, job_queue
from app.services import sync as sync_service

router = APIRouter(prefix="/sync", tags=["sync"])


@dataclass(slots=True)
class SyncAuthContext:
    user_id: int
    device: SyncDevice
    session: AsyncSession


async def sync_context(
    token: Annotated[str | None, Header(alias="X-Sync-Token")] = None,
) -> AsyncGenerator[SyncAuthContext]:
    """校验最小权限 X-Sync-Token 并通过唯一入口 db.scoped_session 开 RLS session。"""
    user_id = sync_service.parse_sync_token_user_id(token)
    if user_id is None or not token:
        raise AppError(
            ErrorCode.UNAUTHENTICATED,
            "同步令牌无效或已吊销",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    async with scoped_session(user_id) as session:
        device = await sync_service.authenticate_device(session, user_id, token)
        yield SyncAuthContext(user_id=user_id, device=device, session=session)


SyncCtx = Annotated[SyncAuthContext, Depends(sync_context)]


# ---------- 请求 / 响应模型 ----------


class SyncDeviceCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=60, description="设备备注名")
    sync_scope: Literal["core_only", "all"] = "core_only"
    auto_discover_new: bool = False


class SyncDeviceOut(BaseModel):
    id: int
    name: str
    token_prefix: str
    sync_scope: str
    auto_discover_new: bool
    last_sync_at: datetime | None = None
    last_stats: dict[str, Any] | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class SyncDeviceCreatedOut(SyncDeviceOut):
    token: str = Field(description="一次性明文同步令牌，仅创建时展示一次")


class WhitelistItemOut(BaseModel):
    person_id: int
    nickname: str
    aliases: list[str]
    platform_ids: dict[str, str]
    circle: str


class WhitelistOut(BaseModel):
    sync_scope: str
    auto_discover_new: bool
    items: list[WhitelistItemOut]


class SyncMessageItemIn(BaseModel):
    speaker: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=4000)
    said_at: datetime | str | None = None


class SyncMessagesIn(BaseModel):
    platform: Literal["wechat", "wecom"]
    external_id: str | None = Field(default=None, max_length=120)
    display_name: str | None = Field(default=None, max_length=120)
    fingerprint: str = Field(min_length=1, max_length=64)
    messages: list[SyncMessageItemIn] = Field(min_length=1, max_length=200)


class SyncMessagesOut(BaseModel):
    scanned: int
    duplicated: int
    denoised: int
    pending_created: int
    skipped: int
    raw_input_id: int | None = None


class SyncQuickIngestJsonIn(BaseModel):
    text: str = Field(min_length=1)
    person_id: int | None = Field(default=None, gt=0)
    self_names: list[str] | str | None = None
    source: str | None = Field(default=None, max_length=64)

    @field_validator("person_id", mode="before")
    @classmethod
    def _empty_person_id_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class SyncQuickIngestOut(BaseModel):
    raw_input_id: int | None = None
    raw_input_ids: list[int]
    status: str
    message_count: int


class SyncQuickIngestResponse(BaseModel):
    data: SyncQuickIngestOut
    meta: dict[str, Any] = Field(default_factory=dict)


@dataclass(slots=True)
class _ParsedQuickIngestRequest:
    text: str | None
    file_bytes: bytes | None
    filename: str | None
    person_id: int | None
    self_names: list[str]
    source: str | None


def _parse_optional_person_id(raw: Any) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "person_id 必须是正整数",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    if val <= 0:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "person_id 必须是正整数",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return val


_MAX_QUICK_JSON_BODY_BYTES = chat_export_parser.MAX_EXPORT_BYTES + 65536


async def _read_bounded_json_body(request: Request, max_bytes: int) -> bytes:
    raw_len = request.headers.get("content-length")
    if raw_len is not None:
        try:
            if int(raw_len) > max_bytes:
                raise AppError(
                    ErrorCode.FILE_TOO_LARGE,
                    "单次提交内容不能超过 5MB",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail={"max_mb": 5},
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                ErrorCode.FILE_TOO_LARGE,
                "单次提交内容不能超过 5MB",
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail={"max_mb": 5},
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _parse_quick_ingest_request(request: Request) -> _ParsedQuickIngestRequest:
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        raw_text = form.get("text")
        text_val = str(raw_text) if isinstance(raw_text, str) else None
        upload = form.get("file") or form.get("image")
        file_bytes: bytes | None = None
        filename: str | None = None
        if upload is not None and hasattr(upload, "read"):
            file_bytes = await upload.read(sync_service.MAX_QUICK_FILE_BYTES + 1)
            if len(file_bytes) > sync_service.MAX_QUICK_FILE_BYTES:
                raise AppError(
                    ErrorCode.FILE_TOO_LARGE,
                    "单次上传文件不能超过 10MB",
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail={"max_mb": 10},
                )
            filename = getattr(upload, "filename", None)
        person_id = _parse_optional_person_id(form.get("person_id"))
        self_names = chat_export_parser.parse_self_names(
            [str(v) for v in form.getlist("self_names")]
        )
        raw_source = form.get("source")
        source = str(raw_source).strip()[:64] if raw_source else None
        return _ParsedQuickIngestRequest(
            text=text_val,
            file_bytes=file_bytes,
            filename=filename,
            person_id=person_id,
            self_names=self_names,
            source=source,
        )

    raw_body = await _read_bounded_json_body(request, _MAX_QUICK_JSON_BODY_BYTES)
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "请求体必须是合法 JSON",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    if not isinstance(body, dict):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "请求体必须是 JSON 对象",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    try:
        parsed = SyncQuickIngestJsonIn.model_validate(body)
    except ValidationError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "参数校验失败",
            status_code=status.HTTP_400_BAD_REQUEST,
        ) from exc
    return _ParsedQuickIngestRequest(
        text=parsed.text,
        file_bytes=None,
        filename=None,
        person_id=parsed.person_id,
        self_names=chat_export_parser.parse_self_names(parsed.self_names),
        source=parsed.source,
    )


def _device_out(device: SyncDevice) -> SyncDeviceOut:
    return SyncDeviceOut(
        id=device.id or 0,
        name=device.name,
        token_prefix=device.token_prefix,
        sync_scope=device.sync_scope,
        auto_discover_new=device.auto_discover_new,
        last_sync_at=device.last_sync_at,
        last_stats=device.last_stats,
        revoked_at=device.revoked_at,
        created_at=device.created_at,
    )


# ---------- 设备治理端点（登录态 + CSRF） ----------


@router.get(
    "/devices",
    response_model=DataResponse[list[SyncDeviceOut]],
    summary="配对设备列表",
)
async def list_sync_devices(
    session: Annotated[AsyncSession, Depends(get_session)],
    _user: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict[str, Any]:
    """列出当前用户全部同步设备（仅回显 token_prefix，不回显明文令牌）。"""
    devices = await sync_service.list_devices(session)
    return ok([_device_out(d) for d in devices])


@router.post(
    "/devices",
    response_model=DataResponse[SyncDeviceCreatedOut],
    status_code=status.HTTP_201_CREATED,
    summary="新增同步设备并生成一次性令牌",
    dependencies=[Depends(require_csrf)],
)
async def create_sync_device(
    payload: SyncDeviceCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """生成高熵同步令牌并仅在本次响应返回明文一次。"""
    device, plaintext = await sync_service.create_device(
        session,
        user.id,
        name=payload.name,
        sync_scope=payload.sync_scope,
        auto_discover_new=payload.auto_discover_new,
    )
    return ok(SyncDeviceCreatedOut(**_device_out(device).model_dump(), token=plaintext))


@router.delete(
    "/devices/{device_id}",
    response_model=DataResponse[SyncDeviceOut],
    summary="远程吊销同步设备",
    dependencies=[Depends(require_csrf)],
)
async def revoke_sync_device(
    device_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    _user: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict[str, Any]:
    """远程解绑/吊销指定设备，对应同步令牌立即失效。"""
    device = await sync_service.revoke_device(session, device_id)
    return ok(_device_out(device))


# ---------- 最小权限同步网关（仅 X-Sync-Token） ----------


@router.get(
    "/whitelist",
    response_model=DataResponse[WhitelistOut],
    summary="拉取联系人同步白名单（最小字段）",
)
async def get_sync_whitelist(ctx: SyncCtx) -> dict[str, Any]:
    """仅返回同步匹配所需最小字段，不含任何事实、往来或隐私详情。"""
    wl = await sync_service.get_whitelist(ctx.session, ctx.device)
    return ok(
        WhitelistOut(
            sync_scope=wl.sync_scope,
            auto_discover_new=wl.auto_discover_new,
            items=[
                WhitelistItemOut(
                    person_id=it.person_id,
                    nickname=it.nickname,
                    aliases=it.aliases,
                    platform_ids=it.platform_ids,
                    circle=it.circle,
                )
                for it in wl.items
            ],
        )
    )


@router.post(
    "/messages",
    response_model=DataResponse[SyncMessagesOut],
    summary="推送单聊文本批次（指纹幂等 + 两级降噪）",
)
async def push_sync_messages(payload: SyncMessagesIn, ctx: SyncCtx) -> dict[str, Any]:
    """接收 PC 只读小助手标准化单聊批次并走 M2 两级降噪与抽取。"""
    res = await sync_service.ingest_sync_messages(
        ctx.session,
        ctx.user_id,
        ctx.device,
        platform=payload.platform,
        external_id=payload.external_id,
        display_name=payload.display_name,
        fingerprint=payload.fingerprint,
        messages=[m.model_dump() for m in payload.messages],
    )
    return ok(
        SyncMessagesOut(
            scanned=res.scanned,
            duplicated=res.duplicated,
            denoised=res.denoised,
            pending_created=res.pending_created,
            skipped=res.skipped,
            raw_input_id=res.raw_input_id,
        )
    )


@router.post(
    "/ingest-quick",
    response_model=SyncQuickIngestResponse,
    summary="快捷同步投喂（桌面热键 / iOS 快捷指令，支持文本、聊记文件与截图）",
)
async def ingest_quick_sync(
    request: Request,
    background: BackgroundTasks,
    ctx: SyncCtx,
) -> dict[str, Any]:
    """仅需 X-Sync-Token（无 Cookie/CSRF），支持 JSON 与 multipart/form-data。"""
    parsed = await _parse_quick_ingest_request(request)
    res = await sync_service.ingest_quick(
        ctx.session,
        ctx.user_id,
        ctx.device,
        text=parsed.text,
        file_bytes=parsed.file_bytes,
        filename=parsed.filename,
        person_id=parsed.person_id,
        self_names=parsed.self_names,
        source=parsed.source,
    )
    if res.queued_targets:
        background.add_task(job_queue.drain_user_queue, ctx.user_id)
    return ok(
        SyncQuickIngestOut(
            raw_input_id=res.raw_input_id,
            raw_input_ids=res.raw_input_ids,
            status=res.status,
            message_count=res.message_count,
        ),
        meta={},
    )
