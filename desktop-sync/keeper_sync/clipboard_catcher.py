"""OS 原生剪贴板捕获与全局快捷键投喂（Cmd+Shift+K / Ctrl+Shift+K）。

合规与只读底线：
  - 绝不读取微信 SQLCipher 密钥，绝不注入/Hook 微信内存或进程；
  - 仅读取用户主动多选复制进操作系统剪贴板的纯文本，并直推至
    `POST /api/sync/ingest-quick`（携带 `X-Sync-Token`），解决 AX/UIA 丢失发言人问题；
  - 全局快捷键在无 pynput、无图形会话（headless/CI）或无权限环境下优雅降级，绝不崩溃。
"""

import logging
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from keeper_sync.client import NetworkSyncError, TokenRevokedError
from keeper_sync.engine import SyncEngine
from keeper_sync.models import TrayStatus, default_hotkey

logger = logging.getLogger(__name__)

_SUBPROCESS_TIMEOUT = 3.0

_MODIFIER_MAP = {
    "cmd": "<cmd>",
    "command": "<cmd>",
    "meta": "<cmd>",
    "super": "<cmd>",
    "win": "<cmd>",
    "ctrl": "<ctrl>",
    "control": "<ctrl>",
    "shift": "<shift>",
    "alt": "<alt>",
    "option": "<alt>",
    "opt": "<alt>",
}


class ClipboardReadError(Exception):
    """操作系统剪贴板读取失败（所有可用后端均不可达或报错）。"""


@dataclass(slots=True)
class ClipboardCaptureResult:
    status: str  # "synced" | "empty" | "idle" | "error"
    reason: str = ""
    raw_input_id: int | None = None
    raw_input_ids: list[int] = field(default_factory=list)
    message_count: int = 0
    backend_status: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "raw_input_id": self.raw_input_id,
            "raw_input_ids": list(self.raw_input_ids),
            "message_count": self.message_count,
            "backend_status": self.backend_status,
        }


def _read_via_subprocess(
    cmd: list[str],
    *,
    empty_stderr_markers: tuple[str, ...] = (),
) -> str:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=_SUBPROCESS_TIMEOUT,
        check=False,
    )
    if proc.returncode == 0:
        return proc.stdout
    stderr_lower = (proc.stderr or "").strip().lower()
    if any(marker in stderr_lower for marker in empty_stderr_markers):
        return ""
    raise ClipboardReadError(f"{cmd[0]} exited with code {proc.returncode}")


def _read_macos_appkit() -> str:
    import AppKit  # type: ignore[import-not-found]

    pb = AppKit.NSPasteboard.generalPasteboard()
    pb_type = getattr(AppKit, "NSPasteboardTypeString", None) or getattr(
        AppKit, "NSStringPboardType", "NSStringPboardType"
    )
    content = pb.stringForType_(pb_type)
    return str(content) if content is not None else ""


def _read_windows_win32() -> str:
    import win32clipboard  # type: ignore[import-not-found]

    win32clipboard.OpenClipboard()
    try:
        if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
            return ""
        data = win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
        return str(data) if data is not None else ""
    finally:
        win32clipboard.CloseClipboard()


def _read_via_tkinter() -> str:
    import tkinter as tk

    root = tk.Tk()
    try:
        root.withdraw()
        try:
            return str(root.clipboard_get())
        except tk.TclError as exc:
            msg = str(exc).lower()
            if "clipboard" in msg and (
                "doesn't exist" in msg or "empty" in msg or "no selection" in msg
            ):
                return ""
            raise
    finally:
        root.destroy()


def _macos_readers() -> list[tuple[str, Callable[[], str]]]:
    return [
        ("pbpaste", lambda: _read_via_subprocess(["pbpaste"])),
        ("AppKit", _read_macos_appkit),
        ("tkinter", _read_via_tkinter),
    ]


def _windows_readers() -> list[tuple[str, Callable[[], str]]]:
    return [
        ("win32clipboard", _read_windows_win32),
        ("tkinter", _read_via_tkinter),
        (
            "powershell",
            lambda: _read_via_subprocess(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard"]
            ),
        ),
    ]


def _linux_readers() -> list[tuple[str, Callable[[], str]]]:
    return [
        (
            "wl-paste",
            lambda: _read_via_subprocess(
                ["wl-paste", "--no-newline"],
                empty_stderr_markers=("nothing is copied", "no selection"),
            ),
        ),
        (
            "xclip",
            lambda: _read_via_subprocess(
                ["xclip", "-o", "-selection", "clipboard"],
                empty_stderr_markers=("target string not available", "no selection"),
            ),
        ),
        (
            "xsel",
            lambda: _read_via_subprocess(
                ["xsel", "--clipboard", "--output"],
                empty_stderr_markers=("no selection",),
            ),
        ),
        ("tkinter", _read_via_tkinter),
    ]


def read_clipboard_text(*, platform: str | None = None) -> str:
    """按操作系统依次尝试原生剪贴板读取后端，全部不可用时抛出 ClipboardReadError。"""
    target = platform if platform is not None else sys.platform
    if target == "darwin":
        readers = _macos_readers()
    elif target == "win32":
        readers = _windows_readers()
    else:
        readers = _linux_readers()

    errors: list[str] = []
    for name, fn in readers:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - OS backends raise platform-specific errors (TclError, pywintypes, etc.)
            errors.append(f"{name}: {type(exc).__name__}")
            continue

    raise ClipboardReadError(f"无法读取系统剪贴板（{', '.join(errors)}）")


def to_pynput_hotkey(hotkey: str | None, *, platform: str | None = None) -> str:
    """将可读快捷键字符串（如 Cmd+Shift+K / Ctrl+Shift+K）转换为 pynput 语法。"""
    raw = (hotkey or "").strip() or default_hotkey(platform)
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        raw = default_hotkey(platform)
        parts = [p.strip() for p in raw.split("+") if p.strip()]

    converted: list[str] = []
    for token in parts:
        low = token.lower()
        if low.startswith("<") and low.endswith(">"):
            converted.append(low)
        elif low in _MODIFIER_MAP:
            converted.append(_MODIFIER_MAP[low])
        else:
            converted.append(low)
    return "+".join(converted)


class GlobalHotkeyListener:
    """全局快捷键监听器（Cmd+Shift+K / Ctrl+Shift+K），缺依赖或无显示环境优雅降级。"""

    def __init__(
        self,
        hotkey: str,
        callback: Callable[[], Any],
        *,
        platform: str | None = None,
        debounce_seconds: float = 0.4,
        backend_factory: Callable[[dict[str, Callable[[], None]]], Any] | None = None,
    ) -> None:
        self.hotkey = hotkey
        self.pynput_hotkey = to_pynput_hotkey(hotkey, platform=platform)
        self._callback = callback
        self._debounce_seconds = max(0.0, float(debounce_seconds))
        self._backend_factory = backend_factory
        self._listener: Any = None
        self._last_trigger_ts: float = 0.0
        self._state_lock = threading.Lock()
        self._callback_lock = threading.Lock()
        self._last_worker: threading.Thread | None = None
        self.active: bool = False
        self.unavailable_reason: str = ""

    def _handle_hotkey(self) -> None:
        with self._state_lock:
            now = time.monotonic()
            if (
                self._debounce_seconds > 0
                and (now - self._last_trigger_ts) < self._debounce_seconds
            ):
                return
            if not self._callback_lock.acquire(blocking=False):
                return
            self._last_trigger_ts = now

        def _run() -> None:
            try:
                self._callback()
            except Exception:
                logger.exception("clipboard hotkey callback raised an unexpected error")
            finally:
                self._callback_lock.release()

        worker = threading.Thread(target=_run, name="keeper-hotkey-dispatch", daemon=True)
        self._last_worker = worker
        worker.start()

    def start(self) -> bool:
        """启动后台快捷键监听；失败时优雅降级返回 False，绝不崩溃。"""
        with self._state_lock:
            if self.active and self._listener is not None:
                return True

            mapping = {self.pynput_hotkey: self._handle_hotkey}
            try:
                if self._backend_factory is not None:
                    listener = self._backend_factory(mapping)
                else:
                    from pynput import keyboard  # type: ignore[import-not-found]

                    listener = keyboard.GlobalHotKeys(mapping)
                listener.start()
            except Exception as exc:  # noqa: BLE001 - pynput/X11/Quartz raise platform-specific display errors
                self._listener = None
                self.active = False
                self.unavailable_reason = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "global hotkey listener unavailable (%s); continuing without global hotkey",
                    type(exc).__name__,
                )
                return False

            self._listener = listener
            self.active = True
            self.unavailable_reason = ""
            logger.info("global hotkey listener active combo=%s", self.pynput_hotkey)
            return True

    def stop(self) -> None:
        """安全停止后台快捷键监听（幂等）。"""
        with self._state_lock:
            listener = self._listener
            self._listener = None
            self.active = False
        if listener is not None:
            try:
                listener.stop()
            except Exception:  # noqa: BLE001 - best-effort shutdown for platform hotkey hook
                logger.debug("ignoring error while stopping hotkey listener")


class ClipboardCatcher:
    """微信多选复制剪贴板捕手：读取剪贴板并直推 POST /api/sync/ingest-quick。"""

    def __init__(
        self,
        engine: SyncEngine,
        *,
        clipboard_reader: Callable[[], str] | None = None,
        on_result: Callable[[ClipboardCaptureResult], None] | None = None,
        hotkey_backend_factory: Callable[[dict[str, Callable[[], None]]], Any] | None = None,
        debounce_seconds: float = 0.4,
    ) -> None:
        self.engine = engine
        self._clipboard_reader = clipboard_reader or read_clipboard_text
        self._on_result = on_result
        self._hotkey_backend_factory = hotkey_backend_factory
        self._debounce_seconds = debounce_seconds
        self._hotkey_listener: GlobalHotkeyListener | None = None
        self._lifecycle_lock = threading.RLock()
        self._capture_lock = threading.Lock()

    @property
    def hotkey_active(self) -> bool:
        with self._lifecycle_lock:
            return bool(self._hotkey_listener and self._hotkey_listener.active)

    def set_on_result(self, callback: Callable[[ClipboardCaptureResult], None] | None) -> None:
        self._on_result = callback

    def start_hotkey(self) -> bool:
        """按当前配置启动全局快捷键监听（禁用或不可用时安全返回 False）。"""
        with self._lifecycle_lock:
            self.stop_hotkey()
            if not self.engine.config.clipboard_hotkey_enabled:
                return False
            self._hotkey_listener = GlobalHotkeyListener(
                self.engine.config.hotkey,
                self.capture_and_push,
                debounce_seconds=self._debounce_seconds,
                backend_factory=self._hotkey_backend_factory,
            )
            return self._hotkey_listener.start()

    def stop_hotkey(self) -> None:
        with self._lifecycle_lock:
            listener = self._hotkey_listener
            self._hotkey_listener = None
        if listener is not None:
            listener.stop()

    def _emit_result(self, result: ClipboardCaptureResult) -> ClipboardCaptureResult:
        if self._on_result is not None:
            try:
                self._on_result(result)
            except Exception:  # noqa: BLE001 - UI callback must not break clipboard capture result
                logger.debug("on_result callback failed")
        return result

    def capture_and_push(
        self,
        *,
        text: str | None = None,
        person_id: int | None = None,
        source: str = "desktop_hotkey",
    ) -> ClipboardCaptureResult:
        """读取系统剪贴板（或传入文本）并推送到 POST /api/sync/ingest-quick。"""
        if not self._capture_lock.acquire(blocking=False):
            return ClipboardCaptureResult(status="idle", reason="busy")
        try:
            return self._capture_and_push_locked(
                text=text,
                person_id=person_id,
                source=source,
            )
        finally:
            self._capture_lock.release()

    def _capture_and_push_locked(
        self,
        *,
        text: str | None = None,
        person_id: int | None = None,
        source: str = "desktop_hotkey",
    ) -> ClipboardCaptureResult:
        if self.engine.config.paused:
            return self._emit_result(ClipboardCaptureResult(status="idle", reason="paused"))
        if not self.engine.config.device_token:
            self.engine.tray_status = TrayStatus.GRAY
            self.engine.notice = "请先在「连接设置」填入服务器地址与设备配对令牌"
            return self._emit_result(ClipboardCaptureResult(status="idle", reason="unpaired"))

        if text is None:
            try:
                raw_text = self._clipboard_reader()
            except ClipboardReadError as exc:
                self.engine.tray_status = TrayStatus.YELLOW
                self.engine.notice = str(exc)
                return self._emit_result(ClipboardCaptureResult(status="error", reason=str(exc)))
        else:
            raw_text = text

        if not raw_text or not raw_text.strip():
            self.engine.notice = "剪贴板为空，请先在微信中多选并复制聊天记录"
            return self._emit_result(
                ClipboardCaptureResult(status="empty", reason="empty_clipboard")
            )

        self_names = self.engine.config.self_names or None
        try:
            data = self.engine._client().ingest_quick(
                raw_text,
                source=source,
                self_names=self_names,
                person_id=person_id,
            )
        except TokenRevokedError as exc:
            self.engine.tray_status = TrayStatus.RED
            self.engine.notice = str(exc)
            return self._emit_result(ClipboardCaptureResult(status="error", reason=str(exc)))
        except (NetworkSyncError, ValueError) as exc:
            self.engine.tray_status = TrayStatus.YELLOW
            self.engine.notice = str(exc)
            return self._emit_result(ClipboardCaptureResult(status="error", reason=str(exc)))

        raw_input_id = data.get("raw_input_id")
        raw_input_ids = [
            int(item) for item in (data.get("raw_input_ids") or []) if item is not None
        ]
        if raw_input_id is not None:
            raw_input_id = int(raw_input_id)
            if not raw_input_ids:
                raw_input_ids = [raw_input_id]
        message_count = int(data.get("message_count", 0))
        backend_status = str(data.get("status") or "accepted")

        self.engine.store.add_today_stats(scanned=1)
        if not self.engine.circuit_broken:
            self.engine.tray_status = TrayStatus.GREEN
            self.engine.notice = ""

        return self._emit_result(
            ClipboardCaptureResult(
                status="synced",
                raw_input_id=raw_input_id,
                raw_input_ids=raw_input_ids,
                message_count=message_count,
                backend_status=backend_status,
            )
        )
