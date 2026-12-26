"""推送：企业微信 webhook / 腾讯 ClawBot / PushPlus 链式降级 + 勿扰静默时段（v1.1.8）。

对应文档：specs/09-reminder.md 5.4

四条规则：
  ① 通道按 priority 从小到大试，前一个失败就换下一个
  ② 全失败只记 WARNING，**不抛异常**——推送挂了不能让整个每日任务挂掉
  ③ 日志里绝不出现 webhook URL / token（隐私红线）
  ④ 非紧急推送在勿扰时段（如 22:00–08:00，按 BUSINESS_TZ 判定）自动静默入队，不打扰用户
"""

import asyncio
import ipaddress
import json
import logging
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows 兜底
    fcntl = None  # type: ignore[assignment]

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
    }
)
_MAX_DEFERRED_PER_USER = 50
_DND_QUEUE_FILENAME = "dnd_deferred_queue.json"
_DND_QUEUE_FILE: Path | None = None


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


def _dnd_queue_path() -> Path:
    if _DND_QUEUE_FILE is not None:
        return _DND_QUEUE_FILE
    return Path(settings.data_dir) / _DND_QUEUE_FILENAME


@contextmanager
def _dnd_file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        if fcntl is not None:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _read_dnd_store(path: Path) -> dict[str, list[dict[str, Any]]]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        cleaned: dict[str, list[dict[str, Any]]] = {}
        for key, items in raw.items():
            if isinstance(items, list):
                cleaned[str(key)] = [x for x in items if isinstance(x, dict)]
        return cleaned
    except Exception as exc:  # noqa: BLE001 - 队列文件损坏时降级为空，不阻塞提醒主流程
        logger.warning("dnd queue read degraded error=%s", type(exc).__name__)
        return {}


def _write_dnd_store(path: Path, data: dict[str, list[dict[str, Any]]]) -> None:
    non_empty = {k: v[-_MAX_DEFERRED_PER_USER:] for k, v in data.items() if v}
    if not non_empty:
        if path.exists():
            path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".dnd_queue_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_fh:
            json.dump(non_empty, tmp_fh, ensure_ascii=False)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _serialize_deferred(item: DeferredPush) -> dict[str, Any]:
    return {
        "user_id": int(item.user_id),
        "title": item.message.title,
        "markdown": item.message.markdown,
        "text": item.message.text,
        "urgent": bool(item.message.urgent),
        "dnd_start": item.dnd_start,
        "dnd_end": item.dnd_end,
        "queued_at": item.queued_at.isoformat(),
    }


def _deserialize_deferred(entry: dict[str, Any]) -> DeferredPush | None:
    try:
        queued_raw = str(entry.get("queued_at") or "")
        queued_at = datetime.fromisoformat(queued_raw) if queued_raw else datetime.now(UTC)
        return DeferredPush(
            user_id=int(entry["user_id"]),
            message=Outgoing(
                title=str(entry["title"]),
                markdown=str(entry["markdown"]),
                text=str(entry["text"]),
                urgent=bool(entry.get("urgent", False)),
            ),
            dnd_start=str(entry["dnd_start"]),
            dnd_end=str(entry["dnd_end"]),
            queued_at=queued_at,
        )
    except Exception:  # noqa: BLE001 - 单条损坏记录跳过，不影响其余待发项
        return None


def _enqueue_deferred(item: DeferredPush) -> None:
    path = _dnd_queue_path()
    try:
        with _dnd_file_lock(path):
            store = _read_dnd_store(path)
            key = str(int(item.user_id))
            bucket = store.get(key, [])
            bucket.append(_serialize_deferred(item))
            store[key] = bucket[-_MAX_DEFERRED_PER_USER:]
            _write_dnd_store(path, store)
    except Exception as exc:  # noqa: BLE001 - 落盘失败只记 WARNING，不带崩提醒流程
        logger.warning(
            "dnd queue persist failed user_id=%s error=%s",
            item.user_id,
            type(exc).__name__,
        )


def is_clawbot_channel(channel: NotificationChannel) -> bool:
    """识别 ClawBot 通道：兼容 kind='clawbot' 或 kind='wecom' + config.provider='clawbot'。"""
    if channel.kind == "clawbot":
        return True
    cfg = channel.config or {}
    return channel.kind == "wecom" and str(cfg.get("provider") or "").strip().lower() == "clawbot"


def normalize_channel_for_storage(
    kind: str,
    config: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """把 ClawBot 归一为 kind='wecom' + config['provider']='clawbot' 以遵循 DB 约束。"""
    cleaned = dict(config or {})
    if kind == "clawbot":
        cleaned["provider"] = "clawbot"
        return "wecom", cleaned
    return kind, cleaned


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
    path = _dnd_queue_path()
    if not path.exists():
        return 0
    with _dnd_file_lock(path):
        store = _read_dnd_store(path)
    return len(store.get(str(int(user_id)), []))


def list_deferred_user_ids() -> list[int]:
    """返回当前勿扰队列中仍有待冲刷消息的用户 ID 列表（供 scheduler 定时调用）。"""
    path = _dnd_queue_path()
    if not path.exists():
        return []
    with _dnd_file_lock(path):
        store = _read_dnd_store(path)
    user_ids: list[int] = []
    for raw_uid, items in store.items():
        if items and raw_uid.isdigit():
            user_ids.append(int(raw_uid))
    return sorted(user_ids)


def pop_deferred_pushes(user_id: int) -> list[DeferredPush]:
    """原子取出并清空某用户暂存的勿扰推送。"""
    path = _dnd_queue_path()
    if not path.exists():
        return []
    with _dnd_file_lock(path):
        store = _read_dnd_store(path)
        raw_items = store.pop(str(int(user_id)), [])
        _write_dnd_store(path, store)
    out: list[DeferredPush] = []
    for entry in raw_items:
        item = _deserialize_deferred(entry)
        if item is not None:
            out.append(item)
    return out


def clear_deferred_pushes() -> None:
    """清空持久化勿扰队列（测试夹具用）。"""
    path = _dnd_queue_path()
    if not path.exists():
        return
    with _dnd_file_lock(path):
        path.unlink(missing_ok=True)


async def _assert_safe_resolved_ips_async(host: str, *, port: int = 443) -> list[str]:
    """在工作线程执行 DNS 解析与内网 IP 拦截，避免阻塞 asyncio 事件循环。"""
    from app.services import settings as settings_service

    return await asyncio.to_thread(settings_service.assert_safe_resolved_ips, host, port=port)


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
        cfg: dict[str, Any] = {"provider": "clawbot"}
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
                kind="wecom",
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

    safe_url = validate_webhook(webhook, resolve_dns=False)
    host = (urlparse(safe_url).hostname or "").lower()
    await _assert_safe_resolved_ips_async(host, port=443)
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
    target_url = validate_clawbot_url(webhook or CLAWBOT_DEFAULT_ENDPOINT, resolve_dns=False)
    host = (urlparse(target_url).hostname or "").lower()
    await _assert_safe_resolved_ips_async(host, port=443)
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
    try:
        body = response.json()
    except ValueError:
        return False
    if not isinstance(body, dict):
        return False
    if "errcode" in body:
        try:
            return int(body["errcode"]) == 0
        except (TypeError, ValueError):
            return False
    if "code" in body:
        try:
            return int(body["code"]) in (0, 200)
        except (TypeError, ValueError):
            return False
    if "ok" in body:
        return body["ok"] is True
    if "success" in body:
        return body["success"] is True
    # Fail-closed：未返回明确成功标志的 HTTP 200 响应一律按失败处理
    return False


async def send_via(channel: NotificationChannel, message: Outgoing) -> bool:
    """按通道类型发一条。任何异常都吞掉，返回 False。"""
    try:
        cfg = channel.config or {}
        if is_clawbot_channel(channel):
            webhook = str(cfg.get("webhook") or "").strip() or None
            token = str(cfg.get("token") or "").strip() or None
            chat_id = str(cfg.get("chat_id") or "").strip() or None
            if not webhook and not token:
                return False
            return await _send_clawbot(
                webhook=webhook, token=token, message=message, chat_id=chat_id
            )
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
        _enqueue_deferred(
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
        _enqueue_deferred(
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
            _enqueue_deferred(item)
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
