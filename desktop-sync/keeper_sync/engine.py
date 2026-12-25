"""同步引擎：串联模式 A 采集、本地隐私拦截、水位游标、指纹防重、断网续传与状态机。"""

import logging
import sys
from dataclasses import dataclass
from typing import Any

from keeper_sync.adapters.base import AccessibilityPermissionError, WindowCaptureAdapter
from keeper_sync.adapters.macos_ax import MacOSAccessibilityAdapter
from keeper_sync.adapters.windows_local_db import (
    CIRCUIT_BREAKER_NOTICE,
    SchemaVersionMismatchError,
    WindowsLocalDbScanner,
)
from keeper_sync.adapters.windows_uia import WindowsUIAAdapter
from keeper_sync.client import NetworkSyncError, SyncApiClient, TokenRevokedError
from keeper_sync.filters import (
    compute_batch_fingerprint,
    matches_whitelist,
    should_block_locally,
)
from keeper_sync.models import (
    CapturedConversation,
    ChatMessage,
    SyncConfig,
    SyncStats,
    TrayStatus,
    WhitelistSnapshot,
)
from keeper_sync.store import LocalStore

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SyncRunOutcome:
    status: str  # "synced" | "blocked_local" | "skipped_scope" | "duplicate" | "queued" | "idle" | "error"
    reason: str = ""
    scanned: int = 0
    duplicated: int = 0
    denoised: int = 0
    pending_created: int = 0


def default_mode_a_adapter() -> WindowCaptureAdapter:
    if sys.platform == "darwin":
        return MacOSAccessibilityAdapter()
    return WindowsUIAAdapter()


class SyncEngine:
    """桌面只读同步核心状态机（严格只读不写，所有网络请求仅走 M5 两个最小权限端点）。"""

    def __init__(
        self,
        store: LocalStore,
        *,
        adapter: WindowCaptureAdapter | None = None,
        client_factory: Any = None,
    ) -> None:
        self.store = store
        self.adapter = adapter or default_mode_a_adapter()
        self._client_factory = client_factory or (
            lambda url, token: SyncApiClient(url, token)
        )
        self.config: SyncConfig = self.store.load_config()
        self.whitelist: WhitelistSnapshot = WhitelistSnapshot()
        self.tray_status: TrayStatus = self._initial_status()
        self.notice: str = ""
        self.circuit_broken: bool = False

    def _initial_status(self) -> TrayStatus:
        if not self.config.device_token or self.config.paused:
            return TrayStatus.GRAY
        return TrayStatus.GREEN

    def _client(self) -> SyncApiClient:
        return self._client_factory(self.config.server_url, self.config.device_token)

    def update_config(self, new_config: SyncConfig) -> None:
        token_changed = new_config.device_token != self.config.device_token
        self.config = new_config
        self.store.save_config(new_config)
        if token_changed:
            self.notice = ""
        if new_config.mode == "mode_a":
            self.circuit_broken = False
        if not new_config.device_token or new_config.paused:
            self.tray_status = TrayStatus.GRAY
        elif self.circuit_broken:
            self.tray_status = TrayStatus.YELLOW
        else:
            self.tray_status = TrayStatus.GREEN

    def toggle_pause(self) -> bool:
        self.config.paused = not self.config.paused
        self.store.save_config(self.config)
        if self.config.paused:
            self.tray_status = TrayStatus.GRAY
            self.notice = "同步已暂停"
        else:
            self.notice = ""
            self.tray_status = TrayStatus.GREEN if self.config.device_token else TrayStatus.GRAY
        return self.config.paused

    def refresh_whitelist(self) -> WhitelistSnapshot:
        """从云端拉取最小字段白名单并更新状态灯。"""
        if not self.config.device_token:
            self.tray_status = TrayStatus.GRAY
            self.notice = "请先在「连接设置」填入服务器地址与设备配对令牌"
            return self.whitelist
        try:
            self.whitelist = self._client().fetch_whitelist()
            if not self.config.paused and not self.circuit_broken:
                self.tray_status = TrayStatus.GREEN
                self.notice = ""
            return self.whitelist
        except TokenRevokedError as exc:
            self.tray_status = TrayStatus.RED
            self.notice = str(exc)
            raise
        except NetworkSyncError as exc:
            self.tray_status = TrayStatus.YELLOW
            self.notice = str(exc)
            raise

    def _conv_key(self, conv: CapturedConversation) -> str:
        peer = (conv.external_id or conv.display_name or "").strip().lower()
        return f"{conv.platform}:{peer}"

    def _slice_after_watermark(
        self, conv: CapturedConversation
    ) -> tuple[list[ChatMessage], str | None]:
        """按持久化水位游标裁出增量消息（防重复回传老消息）。"""
        if not conv.messages:
            return [], None
        key = self._conv_key(conv)
        last_cursor = self.store.get_watermark(key)

        has_ids = all(m.msg_id for m in conv.messages)
        if has_ids:
            if last_cursor is None:
                return list(conv.messages), conv.messages[-1].msg_id
            # 按 msg_id 定位游标位置（支持纯数字单调递增或精确匹配）
            if last_cursor.isdigit():
                last_num = int(last_cursor)
                newer = [
                    m for m in conv.messages if m.msg_id and m.msg_id.isdigit() and int(m.msg_id) > last_num
                ]
                new_cursor = newer[-1].msg_id if newer else last_cursor
                return newer, new_cursor
            for idx, msg in enumerate(conv.messages):
                if msg.msg_id == last_cursor:
                    newer = list(conv.messages[idx + 1 :])
                    return newer, (newer[-1].msg_id if newer else last_cursor)
            return list(conv.messages), conv.messages[-1].msg_id

        # 无 msg_id 时用最后一条消息指纹作为水位游标
        new_cursor = compute_batch_fingerprint(
            conv.platform, conv.external_id, conv.display_name, conv.messages
        )
        if last_cursor == new_cursor:
            return [], last_cursor
        return list(conv.messages), new_cursor

    def process_conversation(
        self, conv: CapturedConversation, *, refresh_wl: bool = False
    ) -> SyncRunOutcome:
        """对单个捕获会话执行：本地拦截 → 白名单校验 → 水位裁切 → 指纹防重 → 推送/离线入队。"""
        if self.config.paused:
            return SyncRunOutcome(status="idle", reason="paused")
        if not self.config.device_token:
            self.tray_status = TrayStatus.GRAY
            return SyncRunOutcome(status="idle", reason="unpaired")

        # 1. 本地隐私闸门（黑名单 & 默认禁群聊）—— 绝不离机！
        blocked, block_reason = should_block_locally(conv, self.config)
        if blocked:
            self.store.add_today_stats(blocked_local=1)
            return SyncRunOutcome(status="blocked_local", reason=block_reason or "blocked")

        # 2. 按需刷新云端白名单
        if refresh_wl or not self.whitelist.items:
            try:
                self.refresh_whitelist()
            except TokenRevokedError as exc:
                return SyncRunOutcome(status="error", reason=str(exc))
            except NetworkSyncError:
                # 断网时仍允许用上次缓存的白名单继续入离线队列
                pass

        # 3. 白名单与圈层范围校验
        allowed, skip_reason = matches_whitelist(conv, self.whitelist)
        if not allowed:
            return SyncRunOutcome(status="skipped_scope", reason=skip_reason or "out_of_scope")

        # 4. 水位游标增量裁切
        delta_messages, next_cursor = self._slice_after_watermark(conv)
        if not delta_messages:
            self.store.add_today_stats(duplicated=1)
            return SyncRunOutcome(status="duplicate", reason="watermark_unchanged", duplicated=1)

        # 5. 确定性指纹防重
        fp = compute_batch_fingerprint(
            conv.platform, conv.external_id, conv.display_name, delta_messages
        )
        if self.store.is_fingerprint_sent(fp):
            self.store.add_today_stats(duplicated=1)
            return SyncRunOutcome(status="duplicate", reason="fingerprint_sent", duplicated=1)

        payload = {
            "platform": conv.platform,
            "external_id": conv.external_id,
            "display_name": conv.display_name,
            "fingerprint": fp,
            "messages": [
                {
                    "speaker": m.speaker,
                    "content": m.content,
                    "said_at": m.said_at,
                }
                for m in delta_messages
            ],
        }

        # 6. 推送云端 M5 网关（401 标红停推；网络异常转本地断网续传队列）
        try:
            data = self._client().push_messages(payload)
        except TokenRevokedError as exc:
            self.tray_status = TrayStatus.RED
            self.notice = str(exc)
            return SyncRunOutcome(status="error", reason=str(exc))
        except NetworkSyncError as exc:
            self.store.enqueue_retry(fp, payload, str(exc))
            self.store.add_today_stats(queued_offline=1)
            self.tray_status = TrayStatus.YELLOW
            self.notice = f"网络异常，已暂存离线队列（待续传 {self.store.retry_queue_size()} 批）"
            return SyncRunOutcome(status="queued", reason=str(exc))

        self.store.mark_fingerprint_sent(fp)
        if next_cursor:
            self.store.set_watermark(self._conv_key(conv), next_cursor)

        scanned = int(data.get("scanned", 1))
        duplicated = int(data.get("duplicated", 0))
        denoised = int(data.get("denoised", 0))
        pending_created = int(data.get("pending_created", 0))
        self.store.add_today_stats(
            scanned=scanned,
            duplicated=duplicated,
            denoised=denoised,
            pending_created=pending_created,
        )
        if not self.circuit_broken:
            self.tray_status = TrayStatus.GREEN
            self.notice = ""
        return SyncRunOutcome(
            status="synced",
            scanned=scanned,
            duplicated=duplicated,
            denoised=denoised,
            pending_created=pending_created,
        )

    def flush_retry_queue(self) -> int:
        """恢复联网后自动续传本地离线队列，返回本次成功发送批次数。"""
        if self.config.paused or not self.config.device_token:
            return 0
        flushed = 0
        for fp, payload in self.store.list_retries():
            if self.store.is_fingerprint_sent(fp):
                self.store.remove_retry(fp)
                continue
            try:
                data = self._client().push_messages(payload)
            except TokenRevokedError as exc:
                self.tray_status = TrayStatus.RED
                self.notice = str(exc)
                break
            except NetworkSyncError:
                break
            self.store.mark_fingerprint_sent(fp)
            self.store.remove_retry(fp)
            self.store.add_today_stats(
                scanned=int(data.get("scanned", 1)),
                duplicated=int(data.get("duplicated", 0)),
                denoised=int(data.get("denoised", 0)),
                pending_created=int(data.get("pending_created", 0)),
            )
            flushed += 1
        if flushed > 0 and self.store.retry_queue_size() == 0 and not self.circuit_broken:
            self.tray_status = TrayStatus.GREEN
            self.notice = ""
        return flushed

    def capture_and_sync_once(self) -> SyncRunOutcome:
        """模式 A 单次快捷键/手动捕获入口。"""
        if self.config.paused:
            return SyncRunOutcome(status="idle", reason="paused")
        self.flush_retry_queue()
        try:
            conv = self.adapter.capture_active_conversation()
        except AccessibilityPermissionError as exc:
            self.tray_status = TrayStatus.YELLOW
            self.notice = str(exc)
            return SyncRunOutcome(status="error", reason=str(exc))
        if conv is None:
            return SyncRunOutcome(status="idle", reason="no_active_chat_window")
        return self.process_conversation(conv, refresh_wl=True)

    def run_mode_b_scan_once(
        self, scanner: WindowsLocalDbScanner | None = None
    ) -> list[SyncRunOutcome]:
        """Batch M6b · 模式 B 本地聊天库只读增量扫描 + 微信版本变化熔断。

        一旦结构校验失败，立即熔断（circuit_broken=True）、托盘标黄并停止后续重试，
        绝不弹窗轰炸，直至用户切回模式 A 或重新配置。
        """
        if self.config.paused or not self.config.device_token:
            return [SyncRunOutcome(status="idle", reason="paused_or_unpaired")]
        if self.circuit_broken:
            # 熔断后立即停止重试，绝不重复轰炸
            return [SyncRunOutcome(status="idle", reason="circuit_broken")]

        self.flush_retry_queue()
        active_scanner = scanner or WindowsLocalDbScanner(self.config.mode_b_db_path)
        watermarks: dict[str, int] = {
            conv_key: int(cursor)
            for conv_key, cursor in self.store.list_watermarks().items()
            if cursor.isdigit()
        }

        try:
            conversations = active_scanner.scan_incremental(watermarks=watermarks)
        except SchemaVersionMismatchError:
            self.circuit_broken = True
            self.tray_status = TrayStatus.YELLOW
            self.notice = CIRCUIT_BREAKER_NOTICE
            logger.warning("mode B circuit breaker tripped due to schema/version mismatch")
            return [SyncRunOutcome(status="error", reason="schema_version_mismatch")]

        if not conversations:
            return [SyncRunOutcome(status="idle", reason="no_new_messages")]

        outcomes: list[SyncRunOutcome] = []
        first = True
        for conv in conversations:
            outcomes.append(self.process_conversation(conv, refresh_wl=first))
            first = False
        return outcomes

    def snapshot_state(self) -> dict[str, Any]:
        stats: SyncStats = self.store.get_today_stats()
        return {
            "tray_status": self.tray_status.value,
            "notice": self.notice,
            "circuit_broken": self.circuit_broken,
            "retry_queue_size": self.store.retry_queue_size(),
            "whitelist_count": len(self.whitelist.items),
            "whitelist_scope": self.whitelist.sync_scope,
            "stats": stats.to_dict(),
            "config": {
                **self.config.to_dict(),
                # 配置页只回显令牌前缀，避免明文长期暴露在页面里
                "device_token_prefix": (
                    self.config.device_token[:16] if self.config.device_token else ""
                ),
                "has_token": bool(self.config.device_token),
                "device_token": "",
            },
        }
