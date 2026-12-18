"""推送：企业微信 webhook → PushPlus 降级。

对应文档：specs/09-reminder.md 5.4

三条规则：
  ① 通道按 priority 从小到大试，前一个失败就换下一个
  ② 全失败只记 WARNING，**不抛异常**——推送挂了不能让整个每日任务挂掉
  ③ 日志里绝不出现 webhook URL / token（隐私红线）
"""

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.notification import NotificationChannel
from app.models.user import User

logger = logging.getLogger(__name__)

WECOM_TIMEOUT = 10.0


@dataclass(frozen=True, slots=True)
class Outgoing:
    """一条待发的消息。markdown 给企微，纯文本给 PushPlus。"""

    title: str
    markdown: str
    text: str


async def list_channels(session: AsyncSession, user_id: int) -> list[NotificationChannel]:
    """用户的通道，按 priority 升序。没配过就返回空列表。"""
    stmt = (
        select(NotificationChannel)
        .where(NotificationChannel.is_active.is_(True))
        .order_by(NotificationChannel.priority, NotificationChannel.id)
    )
    return list((await session.execute(stmt)).scalars().all())


def _fallback_channels(user_id: int) -> list[NotificationChannel]:
    """库表为空时退回 .env 配置，支持企微 → PushPlus 顺序链式降级（B-07）。"""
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
    if settings.pushplus_token:
        channels.append(
            NotificationChannel(
                id=0,
                user_id=user_id,
                kind="pushplus",
                name="环境变量·PushPlus",
                config={"token": settings.pushplus_token.get_secret_value()},
                priority=2,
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


async def send_via(channel: NotificationChannel, message: Outgoing) -> bool:
    """按通道类型发一条。任何异常都吞掉，返回 False。"""
    try:
        if channel.kind == "wecom":
            webhook = str(channel.config.get("webhook") or "")
            if not webhook:
                return False
            return await _send_wecom(webhook, message)
        if channel.kind == "pushplus":
            token = str(channel.config.get("token") or "")
            if not token:
                return False
            return await _send_pushplus(token, message)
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


async def push(session: AsyncSession, user_id: int, message: Outgoing) -> str | None:
    """按优先级尝试所有通道，返回成功的通道名；全失败返回 None。

    多账号 + 走 `.env` 全局兜底通道时，只发不含人名与事实的摘要（见 `_redacted`）：
    那条 webhook 不属于任何用户，原文会把 A 的隐私推到 B 的手机上。
    单账号（当前形态）行为完全不变。
    """
    channels = await effective_channels(session, user_id)
    shared_fallback = False
    if any(channel.id == 0 for channel in channels) and not await _only_one_active_user(session):
        shared_fallback = True
        logger.warning(
            "多账号下走 .env 全局兜底通道，只发摘要不发原文 user_id=%s（处置见 docs/29 D-15）",
            user_id,
        )
    for channel in channels:
        outgoing = _redacted() if shared_fallback and channel.id == 0 else message
        if await send_via(channel, outgoing):
            logger.info("push ok channel=%s", channel.name)
            return channel.name
        logger.warning("push failed, trying next channel=%s", channel.name)
    return None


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
