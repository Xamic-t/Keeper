"""设置与推送通道的业务规则。API 层只取参数、调这里。"""

import ipaddress
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.notification import NotificationChannel
from app.models.user import User
from app.services import notify as notify_service

# D-19：自建 webhook 只放行企业微信官方域名。
# 不做校验时，服务端会用**自己的身份**向任意 URL 发 POST（可打 127.0.0.1:8000、
# 容器元数据、内网服务）——典型 SSRF。
WEBHOOK_HOST_ALLOWLIST = frozenset({"qyapi.weixin.qq.com"})


def validate_webhook(url: str) -> str:
    """校验 webhook：必须 https + 域名在白名单里，且不是 IP 字面量 / 内网地址。"""
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 必须是 https:// 开头的地址",
            status_code=400,
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise AppError(ErrorCode.VALIDATION_ERROR, "webhook 缺主机名", status_code=400)
    if host not in WEBHOOK_HOST_ALLOWLIST:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 域名不在允许列表里（目前只支持企业微信官方域名 qyapi.weixin.qq.com）",
            status_code=400,
        )
    # 白名单是域名，理论上不会是 IP 字面量；这里再挡一层，防止白名单被改宽后漏出内网。
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise AppError(ErrorCode.VALIDATION_ERROR, "webhook 不接受 IP 地址", status_code=400)
    return url.strip()


async def list_channels(session: AsyncSession, user_id: int) -> list[NotificationChannel]:
    """列出账号的推送通道。"""
    return await notify_service.list_channels(session, user_id)


async def load(
    session: AsyncSession, user_id: int
) -> tuple[bool, Decimal, list[NotificationChannel]]:
    """返回（是否保留原图, 小额往来阈值, 通道列表）。"""
    user = await session.get(User, user_id)
    if user is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "请先登录", status_code=401)
    channels = await notify_service.list_channels(session, user_id)
    threshold = (
        Decimal(user.small_ledger_threshold)
        if user.small_ledger_threshold is not None
        else Decimal("200")
    )
    return bool(user.keep_original_images), threshold, channels


async def update_keep_images(
    session: AsyncSession,
    user_id: int,
    value: bool | None,
    *,
    small_ledger_threshold: Decimal | None = None,
) -> tuple[bool, Decimal, list[NotificationChannel]]:
    """改用户设置（保留原图开关、小额往来阈值）；None 表示不改。"""
    user = await session.get(User, user_id)
    if user is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, "请先登录", status_code=401)
    dirty = False
    if value is not None:
        user.keep_original_images = value
        dirty = True
    if small_ledger_threshold is not None:
        user.small_ledger_threshold = small_ledger_threshold
        dirty = True
    if dirty:
        session.add(user)
        await session.commit()
    channels = await notify_service.list_channels(session, user_id)
    threshold = (
        Decimal(user.small_ledger_threshold)
        if user.small_ledger_threshold is not None
        else Decimal("200")
    )
    return bool(user.keep_original_images), threshold, channels


async def create_channel(
    session: AsyncSession,
    user_id: int,
    *,
    kind: str,
    name: str,
    priority: int,
    webhook: str | None,
    token: str | None,
) -> NotificationChannel:
    """新增通道；密钥存 config，列表接口不回显。"""
    config: dict[str, Any] = {}
    if kind == "wecom":
        if not webhook:
            raise AppError(ErrorCode.VALIDATION_ERROR, "企微通道要填 webhook", status_code=400)
        # D-19：防 SSRF
        config["webhook"] = validate_webhook(webhook)
    else:
        if not token:
            raise AppError(ErrorCode.VALIDATION_ERROR, "PushPlus 通道要填 token", status_code=400)
        config["token"] = token

    channel = NotificationChannel(
        user_id=user_id,
        kind=kind,
        name=name,
        config=config,
        priority=priority,
        is_active=True,
    )
    session.add(channel)
    await session.commit()
    return channel


async def delete_channel(session: AsyncSession, channel_id: int) -> None:
    """删掉一条通道。"""
    channel = await session.get(NotificationChannel, channel_id)
    if channel is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个通道", status_code=404)
    await session.delete(channel)
    await session.commit()


async def test_channel(session: AsyncSession, channel_id: int) -> tuple[bool, str]:
    """发一条测试消息，返回（是否成功, 通道名）。失败不抛异常。"""
    channel = await session.get(NotificationChannel, channel_id)
    if channel is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个通道", status_code=404)
    # D-19：存量通道可能是白名单之前建的，测试前再校验一次，避免拿旧数据打内网。
    if channel.kind == "wecom":
        validate_webhook(str((channel.config or {}).get("webhook") or ""))

    message = notify_service.Outgoing(
        title="Keeper 测试推送",
        markdown="这是一条测试消息，收到就说明通道通了。",
        text="这是一条测试消息，收到就说明通道通了。",
    )
    sent = await notify_service.send_via(channel, message)
    return sent, channel.name
