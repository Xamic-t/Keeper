"""数据模型与状态定义（完全独立于主服务，零耦合）。"""

import sys
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


def default_hotkey(platform: str | None = None) -> str:
    """按操作系统返回默认全局剪贴板捕获快捷键。"""
    target = platform if platform is not None else sys.platform
    return "Cmd+Shift+K" if target == "darwin" else "Ctrl+Shift+K"


class TrayStatus(StrEnum):
    GREEN = "green"    # 已连接正常工作
    GRAY = "gray"      # 未配对或已暂停
    YELLOW = "yellow"  # 缺权限 / 版本熔断告警（可恢复）
    RED = "red"        # 令牌失效或被远程吊销（需重绑）


class CaptureMode(StrEnum):
    MODE_A = "mode_a"  # Win + Mac 通用：窗口只读 / 快捷键捕获
    MODE_B = "mode_b"  # Windows 增强：本地聊天库严格只读增量


@dataclass(slots=True)
class ChatMessage:
    speaker: str
    content: str
    said_at: str | None = None
    msg_id: str | None = None  # 本地消息序号/ID，用于推进水位游标


@dataclass(slots=True)
class CapturedConversation:
    platform: str  # "wechat" | "wecom"
    external_id: str | None
    display_name: str
    messages: list[ChatMessage]
    is_group: bool = False


@dataclass(slots=True)
class WhitelistEntry:
    person_id: int
    nickname: str
    aliases: list[str] = field(default_factory=list)
    platform_ids: dict[str, str] = field(default_factory=dict)
    circle: str = "core"


@dataclass(slots=True)
class WhitelistSnapshot:
    sync_scope: str = "core_only"
    auto_discover_new: bool = False
    items: list[WhitelistEntry] = field(default_factory=list)


@dataclass(slots=True)
class SyncConfig:
    server_url: str = "http://127.0.0.1:8000"
    device_token: str = ""
    mode: str = CaptureMode.MODE_A.value
    paused: bool = False
    block_group_chats: bool = True
    blacklist: list[str] = field(default_factory=list)
    autostart: bool = False
    hotkey: str = field(default_factory=default_hotkey)
    clipboard_hotkey_enabled: bool = True
    self_names: list[str] = field(default_factory=list)
    mode_b_db_path: str = ""
    mode_b_interval_minutes: int = 10

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_url": self.server_url,
            "device_token": self.device_token,
            "mode": self.mode,
            "paused": self.paused,
            "block_group_chats": self.block_group_chats,
            "blacklist": list(self.blacklist),
            "autostart": self.autostart,
            "hotkey": self.hotkey,
            "clipboard_hotkey_enabled": self.clipboard_hotkey_enabled,
            "self_names": list(self.self_names),
            "mode_b_db_path": self.mode_b_db_path,
            "mode_b_interval_minutes": self.mode_b_interval_minutes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SyncConfig":
        raw_self_names = data.get("self_names") or []
        if isinstance(raw_self_names, str):
            raw_self_names = [
                part.strip() for part in raw_self_names.replace("，", ",").split(",")
            ]
        return cls(
            server_url=str(data.get("server_url") or "http://127.0.0.1:8000").strip(),
            device_token=str(data.get("device_token") or "").strip(),
            mode=str(data.get("mode") or CaptureMode.MODE_A.value),
            paused=bool(data.get("paused", False)),
            block_group_chats=bool(data.get("block_group_chats", True)),
            blacklist=[str(x).strip() for x in (data.get("blacklist") or []) if str(x).strip()],
            autostart=bool(data.get("autostart", False)),
            hotkey=str(data.get("hotkey") or default_hotkey()).strip() or default_hotkey(),
            clipboard_hotkey_enabled=bool(data.get("clipboard_hotkey_enabled", True)),
            self_names=[str(x).strip() for x in raw_self_names if str(x).strip()],
            mode_b_db_path=str(data.get("mode_b_db_path") or "").strip(),
            mode_b_interval_minutes=max(5, min(60, int(data.get("mode_b_interval_minutes", 10)))),
        )


@dataclass(slots=True)
class SyncStats:
    scanned: int = 0
    duplicated: int = 0
    denoised: int = 0
    pending_created: int = 0
    blocked_local: int = 0
    queued_offline: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "scanned": self.scanned,
            "duplicated": self.duplicated,
            "denoised": self.denoised,
            "pending_created": self.pending_created,
            "blocked_local": self.blocked_local,
            "queued_offline": self.queued_offline,
        }
