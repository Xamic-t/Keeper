"""推送：企业微信 webhook / 腾讯 ClawBot / PushPlus 链式降级 + 勿扰静默时段（v1.1.8）。

对应文档：specs/09-reminder.md 5.4

四条规则：
  ① 通道按 priority 从小到大试，前一个失败就换下一个
  ② 全失败只记 WARNING，**不抛异常**——推送挂了不能让整个每日任务挂掉
  ③ 日志里绝不出现 webhook URL / token（隐私红线）
  ④ 非紧急推送在勿扰时段（如 22:00–08:00，按 BUSINESS_TZ 判定）自动静默入队，不打扰用户
"""

import ipaddress
import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.clock import BUSINESS_TZ
from app.core.errors import AppError, ErrorCode
from app.models.notification import NotificationChannel
from app.models.user import User

logger = logging.getLogger(__name__)

WECOM_TIMEOUT = 10.0
CLAWBOT_DEFAULT_ENDPOINT = "https://api.clawbot.qq.com/v1/notify"
CLAWBOT_HOST_ALLOWLIST = frozenset(
    {
        "api.clawbot.qq.com",
        "open.clawbot.qq.com",
        "claw.qq.com",
        "clawbot.tencent.com",
        "bot.qq.com",
        "qyapi.weixin.qq.com",
    }
)
_MAX_DEFERRED_PER_USER = 50


@dataclass(frozen=True, slots=True)
class Outgoing:
    """一条待发的消息。markdown 给企微/ClawBot，纯文本给 PushPlus。"""

    title: str
    markdown: str
    text: str
    urgent: bool = False


@dataclass(frozen=True, slots=True)
class DeferredPush:
    """勿扰时段暂存的非紧急推送，待离开静默窗后可按需冲刷。"""

    user_id: int
    message: Outgoing
    dnd_start: str
    dnd_end: str
    queued_at: datetime = field(default_factory=lambda: datetime.now(UTC))


_DND_DEFERRED_QUEUE: dict[int, deque[DeferredPush]] = defaultdict(
    lambda: deque(maxlen=_MAX_DEFERRED_PER_USER)
)


def parse_hhmm(raw: str | None) -> time | None:
    """解析 `HH:MM`（00:00–23:59）；无效或空值返回 None。"""
    text = str(raw or "").strip()
    if not text or ":" not in text:
        return None
    parts = text.split(":", 1)
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour=hour, minute=minute)


def is_in_dnd_window(
    dnd_start: str | None,
    dnd_end: str | None,
    *,
    now: datetime | None = None,
) -> bool:
    """按 BUSINESS_TZ 判断给定时刻是否处于勿扰静默窗口（支持跨夜如 22:00–08:00 与日内窗）。"""
    start = parse_hhmm(dnd_start)
    end = parse_hhmm(dnd_end)
    if start is None or end is None or start == end:
        return False

    current_dt = now if now is not None else datetime.now(BUSINESS_TZ)
    if current_dt.tzinfo is None:
        local_dt = current_dt.replace(tzinfo=BUSINESS_TZ)
    else:
        local_dt = current_dt.astimezone(BUSINESS_TZ)
    current_t = local_dt.time().replace(second=0, microsecond=0)

    if start < end:
        return start <= current_t < end
    # 跨夜窗口（例如 22:00 – 08:00）
    return current_t >= start or current_t < end


def peek_deferred_count(user_id: int) -> int:
    """查看某用户当前处于勿扰静默队列中的待发推送条数。"""
    return len(_DND_DEFERRED_QUEUE.get(user_id, ()))


def pop_deferred_pushes(user_id: int) -> list[DeferredPush]:
    """取出并清空某用户暂存的勿扰推送。"""
    bucket = _DND_DEFERRED_QUEUE.pop(user_id, None)
    return list(bucket) if bucket else []


def clear_deferred_pushes() -> None:
    """清空全局内存勿扰队列（测试夹具用）。"""
    _DND_DEFERRED_QUEUE.clear()


def validate_clawbot_url(url: str, *, resolve_dns: bool = False) -> str:
    """校验腾讯 ClawBot 推送地址：仅允许 https + 官方白名单域名 + 443 端口 + 防内网 SSRF。"""
    from app.services.settings import assert_safe_resolved_ips

    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "ClawBot 地址必须是 https:// 开头",
            status_code=400,
        )
    if parsed.username or parsed.password:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "ClawBot 地址不允许携带凭证",
            status_code=400,
        )
    if parsed.port not in (None, 443):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "ClawBot 只允许使用标准 443 端口",
            status_code=400,
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise AppError(ErrorCode.VALIDATION_ERROR, "ClawBot 缺主机名", status_code=400)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise AppError(ErrorCode.VALIDATION_ERROR, "ClawBot 不接受 IP 地址", status_code=400)
    if host not in CLAWBOT_HOST_ALLOWLIST:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "ClawBot 域名不在腾讯官方白名单内",
            status_code=400,
        )
    if resolve_dns:
        assert_safe_resolved_ips(host, port=443)
    return cleaned


async def list_channels(session: AsyncSession, user_id: int) -> list[NotificationChannel]:
    """用户的通道，按 priority 升序。没配过就返回空列表。"""
    stmt = (
        select(NotificationChannel)
        .where(NotificationChannel.is_active.is_(True))
        .order_by(NotificationChannel.priority, NotificationChannel.id)
    )
    return list((await session.execute(stmt)).scalars().all())


def _fallback_channels(user_id: int) -> list[NotificationChannel]:
    """库表为空时退回 .env 配置，支持企微 → ClawBot → PushPlus 顺序链式降级（B-07）。"""
    channels: list[NotificationChannel] = []
    if settings.wecom_webhook:
        channels.append(
            NotificationChannel(
                id=0,
                user_id=user_id,
                kind="wecom",
                name="环境变量·企微",
                config={"webhook": settings.wecom_webhook},
                priority=1,
            )
        )
    clawbot_webhook = getattr(settings, "clawbot_webhook", None)
    clawbot_token = getattr(settings, "clawbot_token", None)
    if clawbot_webhook or clawbot_token:
        cfg: dict[str, Any] = {}
        if clawbot_webhook:
            cfg["webhook"] = clawbot_webhook
        if clawbot_token:
            cfg["token"] = (
                clawbot_token.get_secret_value()
                if hasattr(clawbot_token, "get_secret_value")
                else str(clawbot_token)
            )
        channels.append(
            NotificationChannel(
                id=0,
                user_id=user_id,
                kind="clawbot",
                name="环境变量·ClawBot",
                config=cfg,
                priority=2,
            )
        )
    if settings.pushplus_token:
        channels.append(
            NotificationChannel(
                id=0,
                user_id=user_id,
                kind="pushplus",
                name="环境变量·PushPlus",
                config={"token": settings.pushplus_token.get_secret_value()},
                priority=3,
            )
        )
    return channels


def _fallback_channel(user_id: int) -> NotificationChannel | None:
    """兼容旧调用点：返回首个环境变量兜底通道。"""
    channels = _fallback_channels(user_id)
    return channels[0] if channels else None


async def _only_one_active_user(session: AsyncSession) -> bool:
    """系统里是不是只有一个活跃账号。

    `users` 是白名单表（登录前就要查），不受 RLS 限制，所以这里能数全量。
    """
    total = (
        await session.execute(
            select(func.count()).select_from(User).where(User.is_active.is_(True))
        )
    ).scalar_one()
    return total <= 1


async def effective_channels(session: AsyncSession, user_id: int) -> list[NotificationChannel]:
    """实际可用的通道列表：库里的优先，一条都没有才用环境变量链式兜底。"""
    channels = await list_channels(session, user_id)
    if channels:
        return channels
    return _fallback_channels(user_id)


def _redacted() -> Outgoing:
    """多账号下走全局兜底通道时发出去的内容：只有一句提醒，不带任何人名与事实。

    `.env` 里的 webhook / token 是全局的、不属于任何用户。多账号时如果照发原文，
    A 的提醒内容（人名、事实、依据、话术）就会出现在 B 的手机上。
    """
    return Outgoing(
        title="Keeper 有新提醒",
        markdown="有新的提醒待查看，打开 Keeper 看详情。",
        text="有新的提醒待查看，打开 Keeper 看详情。",
    )


async def _send_wecom(webhook: str, message: Outgoing) -> bool:
    from app.services.settings import validate_webhook

    safe_url = validate_webhook(webhook, resolve_dns=True)
    payload: dict[str, Any] = {
        "msgtype": "markdown",
        "markdown": {"content": f"**{message.title}**\n{message.markdown}"},
    }
    async with httpx.AsyncClient(timeout=WECOM_TIMEOUT, follow_redirects=False) as client:
        response = await client.post(safe_url, json=payload)
    if response.status_code != 200:
        return False
    body = response.json()
    return bool(body.get("errcode") == 0)


async def _send_pushplus(token: str, message: Outgoing) -> bool:
    payload = {"token": token, "title": message.title, "content": message.text, "template": "txt"}
    async with httpx.AsyncClient(timeout=WECOM_TIMEOUT, follow_redirects=False) as client:
        response = await client.post("https://www.pushplus.plus/send", json=payload)
    if response.status_code != 200:
        return False
    return bool(response.json().get("code") == 200)


async def _send_clawbot(
    *,
    webhook: str | None,
    token: str | None,
    message: Outgoing,
    chat_id: str | None = None,
) -> bool:
    """腾讯 ClawBot 零配置推送适配器：支持 webhook 直推或官方 endpoint + Bearer token。"""
    target_url = validate_clawbot_url(webhook or CLAWBOT_DEFAULT_ENDPOINT, resolve_dns=True)
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload: dict[str, Any] = {
        "msgtype": "markdown",
        "title": message.title,
        "markdown": {"content": f"**{message.title}**\n{message.markdown}"},
        "text": message.text,
    }
    if chat_id:
        payload["chat_id"] = chat_id

    async with httpx.AsyncClient(timeout=WECOM_TIMEOUT, follow_redirects=False) as client:
        response = await client.post(target_url, json=payload, headers=headers)
    if response.status_code != 200:
        return False
    body = response.json()
    if not isinstance(body, dict):
        return False
    if "errcode" in body:
        return int(body["errcode"]) == 0
    if "code" in body:
        return int(body["code"]) in (0, 200)
    return bool(body.get("ok", True))


async def send_via(channel: NotificationChannel, message: Outgoing) -> bool:
    """按通道类型发一条。任何异常都吞掉，返回 False。"""
    try:
        cfg = channel.config or {}
        if channel.kind == "wecom":
            webhook = str(cfg.get("webhook") or "")
            if not webhook:
                return False
            return await _send_wecom(webhook, message)
        if channel.kind == "pushplus":
            token = str(cfg.get("token") or "")
            if not token:
                return False
            return await _send_pushplus(token, message)
        if channel.kind == "clawbot":
            webhook = str(cfg.get("webhook") or "").strip() or None
            token = str(cfg.get("token") or "").strip() or None
            chat_id = str(cfg.get("chat_id") or "").strip() or None
            if not webhook and not token:
                return False
            return await _send_clawbot(
                webhook=webhook, token=token, message=message, chat_id=chat_id
            )
        logger.warning("unknown channel kind=%s", channel.kind)
        return False
    except Exception as exc:  # noqa: BLE001 — 推送失败不能影响主流程
        logger.warning(
            "push failed channel=%s kind=%s error=%s",
            channel.name,
            channel.kind,
            type(exc).__name__,
        )
        return False


def _resolve_channel_dnd(
    channel: NotificationChannel,
    explicit_start: str | None,
    explicit_end: str | None,
) -> tuple[str | None, str | None]:
    if explicit_start and explicit_end:
        return explicit_start, explicit_end
    cfg = channel.config or {}
    cfg_start = str(cfg.get("dnd_start") or "").strip() or None
    cfg_end = str(cfg.get("dnd_end") or "").strip() or None
    return cfg_start, cfg_end


async def push(
    session: AsyncSession,
    user_id: int,
    message: Outgoing,
    *,
    dnd_start: str | None = None,
    dnd_end: str | None = None,
    now: datetime | None = None,
    urgent: bool = False,
) -> str | None:
    """按优先级尝试所有通道，返回成功的通道名；全失败或勿扰静默返回 None。

    - 若处于勿扰时段且消息非紧急（`urgent=False` 且 `message.urgent=False`），
      将消息静默暂存到内存勿扰队列并跳过外发，避免深夜打扰。
    - 多账号 + 走 `.env` 全局兜底通道时，只发不含人名与事实的摘要（见 `_redacted`）。
    """
    is_urgent = bool(urgent or message.urgent)
    if not is_urgent and is_in_dnd_window(dnd_start, dnd_end, now=now):
        _DND_DEFERRED_QUEUE[user_id].append(
            DeferredPush(
                user_id=user_id,
                message=message,
                dnd_start=str(dnd_start),
                dnd_end=str(dnd_end),
            )
        )
        logger.info(
            "push deferred by dnd user_id=%s window=%s-%s",
            user_id,
            dnd_start,
            dnd_end,
        )
        return None

    channels = await effective_channels(session, user_id)
    shared_fallback = False
    if any(channel.id == 0 for channel in channels) and not await _only_one_active_user(session):
        shared_fallback = True
        logger.warning(
            "多账号下走 .env 全局兜底通道，只发摘要不发原文 user_id=%s（处置见 docs/29 D-15）",
            user_id,
        )

    deferred_window: tuple[str, str] | None = None
    for channel in channels:
        ch_start, ch_end = _resolve_channel_dnd(channel, dnd_start, dnd_end)
        if not is_urgent and is_in_dnd_window(ch_start, ch_end, now=now):
            if deferred_window is None and ch_start and ch_end:
                deferred_window = (ch_start, ch_end)
            logger.info(
                "channel suppressed by dnd user_id=%s channel=%s",
                user_id,
                channel.name,
            )
            continue
        outgoing = _redacted() if shared_fallback and channel.id == 0 else message
        if await send_via(channel, outgoing):
            logger.info("push ok channel=%s", channel.name)
            return channel.name
        logger.warning("push failed, trying next channel=%s", channel.name)

    if deferred_window is not None:
        _DND_DEFERRED_QUEUE[user_id].append(
            DeferredPush(
                user_id=user_id,
                message=message,
                dnd_start=deferred_window[0],
                dnd_end=deferred_window[1],
            )
        )
    return None


async def flush_deferred(
    session: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> int:
    """离开勿扰时段后重放该用户暂存的推送，返回成功送达条数；仍在静默窗内的保留原位。"""
    queued = pop_deferred_pushes(user_id)
    if not queued:
        return 0
    sent = 0
    for item in queued:
        if is_in_dnd_window(item.dnd_start, item.dnd_end, now=now):
            _DND_DEFERRED_QUEUE[user_id].append(item)
            continue
        result = await push(session, user_id, item.message, now=now)
        if result is not None:
            sent += 1
    return sent


def render(message_payload: dict[str, Any], fallback_title: str) -> Outgoing:
    """把提醒 payload 拼成两条消息体（markdown 与纯文本）。"""
    headline = str(message_payload.get("headline") or fallback_title)
    suggestion = str(message_payload.get("suggestion") or "")
    reasons = message_payload.get("reasons") or []
    script = str(message_payload.get("script") or "")

    reason_lines = "\n".join(f"- {reason}" for reason in reasons if reason)
    markdown = f"{suggestion}\n\n**依据**\n{reason_lines or '- （模型没给依据）'}"
    if script:
        markdown += f"\n\n**可以这样发**\n{script}"

    text = f"{headline}\n{suggestion}\n"
    if reason_lines:
        text += f"\n依据：\n{reason_lines}\n"
    if script:
        text += f"\n话术：{script}\n"

    return Outgoing(title=headline, markdown=markdown, text=text)
