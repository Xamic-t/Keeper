"""macOS 模式 A：基于系统 Accessibility（System Events 只读）的前台单聊窗口采集器。

安全底线：
  · 仅执行只读 `name` / `value` 属性查询，绝不调用 click / keystroke / set value；
  · 未授辅助功能权限时明确抛出 AccessibilityPermissionError，引导用户在系统设置授权。
"""

import subprocess
import sys

from keeper_sync.adapters.base import AccessibilityPermissionError, WindowCaptureAdapter
from keeper_sync.models import CapturedConversation, ChatMessage

_MACOS_PERM_HINT = (
    "未获得 macOS 辅助功能权限，无法只读微信窗口。"
    "请打开「系统设置 → 隐私与安全性 → 辅助功能」，勾选本程序后重试。"
)

_APPLE_SCRIPT = r"""
tell application "System Events"
    set frontApp to name of first application process whose frontmost is true
    if frontApp is not "WeChat" and frontApp is not "微信" and frontApp is not "企业微信" and frontApp is not "WeCom" then
        return "NOT_TARGET"
    end if
    tell process frontApp
        if (count of windows) is 0 then
            return "NO_WINDOW"
        end if
        set winTitle to name of front window
        set texts to value of static texts of front window
        return frontApp & "\n" & winTitle & "\n---\n" & (texts as string)
    end tell
end tell
"""


def parse_macos_ax_output(raw_output: str) -> CapturedConversation | None:
    """解析只读 AX 输出文本为标准化 CapturedConversation（可独立脱离 OS 单测）。"""
    cleaned = (raw_output or "").strip()
    if not cleaned or cleaned in {"NOT_TARGET", "NO_WINDOW"}:
        return None
    if "\n---\n" not in cleaned:
        return None
    header, body = cleaned.split("\n---\n", 1)
    header_lines = [line.strip() for line in header.splitlines() if line.strip()]
    if len(header_lines) < 2:
        return None
    app_name, win_title = header_lines[0], header_lines[1]
    platform = "wecom" if app_name in {"企业微信", "WeCom"} else "wechat"

    lines = [line.strip() for line in body.splitlines() if line.strip()]
    messages = [
        ChatMessage(speaker=win_title, content=line)
        for line in lines
        if line != win_title and len(line) <= 2000
    ]
    if not messages:
        return None
    return CapturedConversation(
        platform=platform,
        external_id=None,
        display_name=win_title,
        messages=messages,
    )


class MacOSAccessibilityAdapter(WindowCaptureAdapter):
    """macOS 严格只读窗口采集适配器。"""

    def capture_active_conversation(self) -> CapturedConversation | None:
        if sys.platform != "darwin":
            return None
        try:
            proc = subprocess.run(
                ["osascript", "-e", _APPLE_SCRIPT],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None

        stderr = (proc.stderr or "").lower()
        if proc.returncode != 0:
            if "not allowed assistive access" in stderr or "1002" in stderr or "辅助" in stderr:
                raise AccessibilityPermissionError(_MACOS_PERM_HINT)
            return None
        return parse_macos_ax_output(proc.stdout)
