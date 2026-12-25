"""设置与推送通道路由。

对应文档：docs/07-后端设计.md 5.1（设置 / 通知通道）

通道的 webhook / token 是敏感信息：**列表接口不返回原文**，只回 kind、name、priority。
"""

from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as app_settings
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.notification import NotificationChannel
from app.services import assistant_stream as assistant_stream_service
from app.services import conversation as conversation_service
from app.services import data_export as data_export_service
from app.services import extract as extract_service
from app.services import preference_inference as preference_service
from app.services import profile as profile_service
from app.services import quota as quota_service
from app.services import reminder as reminder_service
from app.services import settings as settings_service

router = APIRouter(tags=["settings"])


class PromptVersionsOut(BaseModel):
    """当前生效的 prompt 版本（v3.8 · docs/50 D3）：只读展示，不开放编辑。"""

    extract: str
    assistant: str
    harness_task: str
    reminder: str
    summary: str
    infer_preference: str


class ModelsOut(BaseModel):
    """当前模型（只给名字，不给 key）。设置页「助理」分组只读展示。"""

    vision: str
    fallback: str


class SettingsOut(BaseModel):
    keep_original_images: bool
    small_ledger_threshold: Decimal = Decimal("200")
    channels: list["ChannelOut"]
    prompt_versions: PromptVersionsOut
    models: ModelsOut


class SettingsIn(BaseModel):
    keep_original_images: bool | None = None
    small_ledger_threshold: Decimal | None = Field(default=None, ge=0, le=100000)


class ChannelIn(BaseModel):
    kind: Literal["wecom", "pushplus"]
    name: str = Field(min_length=1, max_length=50)
    webhook: str | None = Field(default=None, max_length=500)
    token: str | None = Field(default=None, max_length=500)
    priority: int = Field(default=100, ge=1, le=999)


class ChannelOut(BaseModel):
    id: int
    kind: str
    name: str
    priority: int
    is_active: bool
    has_secret: bool = Field(description="是否已配置密钥（不回显原文）")


class TestResultOut(BaseModel):
    ok: bool
    channel: str


class QuotaMetricOut(BaseModel):
    used: int
    limit: int
    remaining: int
    ratio: float
    warning: bool
    exceeded: bool


class QuotaPairOut(BaseModel):
    daily: QuotaMetricOut
    monthly: QuotaMetricOut


class QuotaAsrOut(QuotaPairOut):
    monthly_minutes: QuotaMetricOut


class QuotaStatusOut(BaseModel):
    plan_tier: str
    date: str
    month: str
    warn_ratio: float
    extract: QuotaPairOut
    chat: QuotaPairOut
    asr: QuotaAsrOut
    warnings: list[str]


def _settings_out(
    keep_images: bool, threshold: Decimal, channels: list[NotificationChannel]
) -> SettingsOut:
    """GET 与 PATCH 共用同一个响应构造：少写一处就不会漏字段（v3.8 加过 prompt 版本）。"""
    return SettingsOut(
        keep_original_images=keep_images,
        small_ledger_threshold=threshold,
        channels=[_channel_out(item) for item in channels],
        prompt_versions=PromptVersionsOut(
            extract=extract_service.PROMPT_VERSION,
            assistant=conversation_service.PROMPT_VERSION,
            harness_task=assistant_stream_service.PROMPT_VERSION,
            reminder=reminder_service.PROMPT_VERSION,
            summary=profile_service.PROMPT_VERSION,
            infer_preference=preference_service.PROMPT_VERSION,
        ),
        models=ModelsOut(
            vision=app_settings.vision_model,
            fallback=app_settings.fallback_model,
        ),
    )


def _channel_out(channel: NotificationChannel) -> ChannelOut:
    return ChannelOut(
        id=channel.id or 0,
        kind=channel.kind,
        name=channel.name,
        priority=channel.priority,
        is_active=channel.is_active,
        has_secret=bool(channel.config),
    )


@router.get("/settings", response_model=DataResponse[SettingsOut], summary="读设置")
async def get_settings(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """返回用户设置与已配置的推送通道。"""
    keep_images, threshold, channels = await settings_service.load(session, user.id)
    return ok(_settings_out(keep_images, threshold, channels))


@router.get(
    "/settings/quota",
    response_model=DataResponse[QuotaStatusOut],
    summary="当前账号 AI 配额与用量状态",
)
async def get_quota(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """返回租户套餐档位、日/月用量与 80% 软预警。"""
    return ok(QuotaStatusOut(**(await quota_service.get_quota_status(session, user_id=user.id))))


@router.get(
    "/settings/export-data",
    summary="全量个人数据便携导出（JSON / Markdown，可选脱敏）",
)
async def export_user_data(
    _: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    export_format: Annotated[Literal["json", "md"], Query(alias="format")] = "json",
    redact: Annotated[bool, Query(description="是否对实名/手机/微信/证件号等确定性脱敏")] = False,
) -> Response:
    """导出当前用户全部业务数据备份，支持确定性脱敏，以附件形式下载。"""
    bundle = await data_export_service.export_user_backup(
        session, fmt=export_format, redact=redact
    )
    return Response(
        content=bundle.content.encode("utf-8"),
        media_type=bundle.media_type,
        headers={"Content-Disposition": bundle.content_disposition},
    )


@router.patch(
    "/settings",
    response_model=DataResponse[SettingsOut],
    summary="改设置",
    dependencies=[Depends(require_csrf)],
)
async def update_settings(
    payload: SettingsIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """改用户设置（保留原图开关、小额往来阈值）。"""
    keep_images, threshold, channels = await settings_service.update_keep_images(
        session,
        user.id,
        payload.keep_original_images,
        small_ledger_threshold=payload.small_ledger_threshold,
    )
    return ok(_settings_out(keep_images, threshold, channels))


@router.get(
    "/notification-channels",
    response_model=DataResponse[list[ChannelOut]],
    summary="通道列表",
)
async def list_channels(
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict[str, Any]:
    """列出推送通道（不返回密钥原文）。"""
    channels = await settings_service.list_channels(session, user.id)
    return ok([_channel_out(item) for item in channels])


@router.post(
    "/notification-channels",
    response_model=DataResponse[ChannelOut],
    status_code=status.HTTP_201_CREATED,
    summary="新增通道",
    dependencies=[Depends(require_csrf)],
)
async def create_channel(
    payload: ChannelIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """新增一条推送通道。webhook / token 存进 config，列表接口不显示。"""
    channel = await settings_service.create_channel(
        session,
        user.id,
        kind=payload.kind,
        name=payload.name,
        priority=payload.priority,
        webhook=payload.webhook,
        token=payload.token,
    )
    return ok(_channel_out(channel))


@router.delete(
    "/notification-channels/{channel_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删通道",
    dependencies=[Depends(require_csrf)],
)
async def delete_channel(
    channel_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """删掉一条通道。"""
    await settings_service.delete_channel(session, channel_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/notification-channels/{channel_id}/test",
    response_model=DataResponse[TestResultOut],
    summary="测试推送",
    dependencies=[Depends(require_csrf)],
)
async def test_channel(
    channel_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """往这条通道发一条测试消息。失败返回 ok=false，不抛异常。"""
    sent, name = await settings_service.test_channel(session, channel_id)
    return ok(TestResultOut(ok=sent, channel=name))


SettingsOut.model_rebuild()
