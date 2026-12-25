"""设置与推送通道的业务规则。API 层只取参数、调这里。"""

import ipaddress
import socket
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


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判定是否为内网 / 回环 / 链路本地 / 云元数据 / 保留地址（防 SSRF）。"""
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_safe_resolved_ips(host: str, *, port: int = 443) -> list[str]:
    """解析域名并确保全部结果 IP 均为公网可达地址，防 DNS Rebinding / 内网探测。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 域名解析失败，已拒绝发送",
            status_code=400,
        ) from exc

    resolved: list[str] = []
    for _fam, _kind, _proto, _canon, sockaddr in infos:
        raw_ip = str(sockaddr[0])
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_forbidden_ip(ip_obj):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "webhook 解析到内网或保留地址，已拦截（SSRF 防护）",
                status_code=400,
            )
        if raw_ip not in resolved:
            resolved.append(raw_ip)

    if not resolved:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 域名未解析到有效公网地址",
            status_code=400,
        )
    return resolved


def validate_webhook(url: str, *, resolve_dns: bool = False) -> str:
    """校验 webhook：必须 https + 官方白名单域名 + 禁非 443 端口/凭证 + 禁内网/元数据 IP。"""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 必须是 https:// 开头的地址",
            status_code=400,
        )
    if parsed.username or parsed.password:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 不允许携带用户名或口令",
            status_code=400,
        )
    if parsed.port not in (None, 443):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 只允许使用标准 443 端口",
            status_code=400,
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise AppError(ErrorCode.VALIDATION_ERROR, "webhook 缺主机名", status_code=400)
    # 白名单外一律拦截；IP 字面量也再挡一层，防止白名单被改宽后漏出内网
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise AppError(ErrorCode.VALIDATION_ERROR, "webhook 不接受 IP 地址", status_code=400)
    if host not in WEBHOOK_HOST_ALLOWLIST:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "webhook 域名不在允许列表里（目前只支持企业微信官方域名 qyapi.weixin.qq.com）",
            status_code=400,
        )
    if resolve_dns:
        assert_safe_resolved_ips(host, port=443)
    return cleaned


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
    chat_id: str | None = None,
    provider: str | None = None,
) -> NotificationChannel:
    """新增通道；密钥存 config，不回显。ClawBot 落为 kind='wecom'+provider='clawbot'。"""
    config: dict[str, Any] = {}
    is_clawbot = kind == "clawbot" or (
        kind == "wecom" and str(provider or "").strip().lower() == "clawbot"
    )
    if is_clawbot:
        if not webhook and not token:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "ClawBot 通道至少要填 webhook 或 token",
                status_code=400,
            )
        if webhook:
            config["webhook"] = notify_service.validate_clawbot_url(webhook)
        if token:
            config["token"] = token
        if chat_id:
            config["chat_id"] = chat_id
        stored_kind, config = notify_service.normalize_channel_for_storage("clawbot", config)
    elif kind == "wecom":
        if not webhook:
            raise AppError(ErrorCode.VALIDATION_ERROR, "企微通道要填 webhook", status_code=400)
        # D-19：防 SSRF
        config["webhook"] = validate_webhook(webhook)
        stored_kind = "wecom"
    else:
        if not token:
            raise AppError(ErrorCode.VALIDATION_ERROR, "PushPlus 通道要填 token", status_code=400)
        config["token"] = token
        stored_kind = kind

    channel = NotificationChannel(
        user_id=user_id,
        kind=stored_kind,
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
    if notify_service.is_clawbot_channel(channel):
        raw_webhook = str((channel.config or {}).get("webhook") or "").strip()
        if raw_webhook:
            notify_service.validate_clawbot_url(raw_webhook)
    elif channel.kind == "wecom":
        validate_webhook(str((channel.config or {}).get("webhook") or ""))

    message = notify_service.Outgoing(
        title="Keeper 测试推送",
        markdown="这是一条测试消息，收到就说明通道通了。",
        text="这是一条测试消息，收到就说明通道通了。",
    )
    sent = await notify_service.send_via(channel, message)
    return sent, channel.name
