"""本地隐私闸门、群聊拦截、白名单匹配与确定性批次指纹计算。

核心红线：
  ① 命中本地「永不同步黑名单」或群聊（默认禁止）的消息直接在本地丢弃，绝不离机；
  ② 同一平台 + 对方标识 + 消息内容范围永远产出同一 SHA-256 指纹，确保幂等 0 重复。
"""

import hashlib
import re
from collections.abc import Sequence

from keeper_sync.models import (
    CapturedConversation,
    ChatMessage,
    SyncConfig,
    WhitelistSnapshot,
)

# 常见微信/企微群聊标识：@chatroom、标题含人数括号（如「烘焙VIP群(42)」或「内部群 (8)」）
_GROUP_TITLE_RE = re.compile(r"[\(（]\s*\d{2,4}\s*[\)）]\s*$")
_GROUP_ID_SUFFIXES = ("@chatroom", "@im.chatroom")
_GROUP_ID_PREFIXES = ("R:", "chatroom_")


def is_group_conversation(conv: CapturedConversation) -> bool:
    """判定该会话是否为群聊（宁严勿漏）。"""
    if conv.is_group:
        return True
    ext = (conv.external_id or "").strip().lower()
    if ext and (ext.endswith(_GROUP_ID_SUFFIXES) or ext.startswith(("r:", "chatroom_"))):
        return True
    title = (conv.display_name or "").strip()
    return bool(_GROUP_TITLE_RE.search(title))


def is_blacklisted(conv: CapturedConversation, blacklist: Sequence[str]) -> bool:
    """判定该会话是否命中本地「永不同步黑名单」（不区分大小写，匹配备注名或外部 ID）。"""
    norm_set = {entry.strip().lower() for entry in blacklist if entry and entry.strip()}
    if not norm_set:
        return False
    ext = (conv.external_id or "").strip().lower()
    name = (conv.display_name or "").strip().lower()
    if ext and ext in norm_set:
        return True
    return bool(name and name in norm_set)


def should_block_locally(
    conv: CapturedConversation, config: SyncConfig
) -> tuple[bool, str | None]:
    """本地拦截闸门：命中群聊或黑名单直接拦截，绝不发往云端。"""
    if config.block_group_chats and is_group_conversation(conv):
        return True, "group_chat_blocked"
    if is_blacklisted(conv, config.blacklist):
        return True, "blacklisted_locally"
    return False, None


def matches_whitelist(
    conv: CapturedConversation, whitelist: WhitelistSnapshot
) -> tuple[bool, str | None]:
    """按云端下发的 sync_scope / 白名单决定是否允许上传该单聊会话。"""
    ext = (conv.external_id or "").strip()
    name = (conv.display_name or "").strip().lower()

    matched_circle: str | None = None
    for entry in whitelist.items:
        if ext and entry.platform_ids.get(conv.platform, "").strip() == ext:
            matched_circle = entry.circle
            break
        candidates = [entry.nickname.strip().lower()] + [
            a.strip().lower() for a in entry.aliases if a.strip()
        ]
        if name and name in candidates:
            matched_circle = entry.circle
            break

    if whitelist.sync_scope == "core_only":
        if matched_circle == "core":
            return True, None
        return False, "not_in_core_whitelist"

    # sync_scope == "all"
    if matched_circle is not None:
        return True, None
    if whitelist.auto_discover_new:
        return True, None
    return False, "stranger_auto_discover_disabled"


def compute_batch_fingerprint(
    platform: str,
    external_id: str | None,
    display_name: str,
    messages: Sequence[ChatMessage],
) -> str:
    """按平台 + 对方标识 + 标准化消息序列生成确定性 48 位 hex 指纹。"""
    peer_key = (external_id or display_name or "").strip().lower()
    parts = [f"p={platform.strip().lower()}", f"peer={peer_key}"]
    for msg in messages:
        speaker = (msg.speaker or "").strip()
        content = re.sub(r"\s+", " ", (msg.content or "").strip())
        ts = (msg.said_at or "").strip()
        mid = (msg.msg_id or "").strip()
        parts.append(f"{mid}|{ts}|{speaker}|{content}")
    digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
    return digest[:48]
