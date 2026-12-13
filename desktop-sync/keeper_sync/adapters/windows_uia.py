"""Windows 模式 A：基于 Windows UI Automation（只读）的前台单聊窗口采集器。

安全底线：
  · 严格只读 UIA 控件树文本节点，绝不触发 Invoke/SendKeys/写操作；
  · 在非 Windows 平台（如 macOS 开发机）调用时安全降级返回 None，不崩溃。
"""

import sys

from keeper_sync.adapters.base import AccessibilityPermissionError, WindowCaptureAdapter
from keeper_sync.models import CapturedConversation, ChatMessage

_WIN_PROCESS_MAP = {
    "wechat.exe": "wechat",
    "weixin.exe": "wechat",
    "wxwork.exe": "wecom",
}


def parse_windows_uia_lines(
    *,
    process_name: str,
    window_title: str,
    text_items: list[str],
) -> CapturedConversation | None:
    """将 UIA 控件树提取出的纯文本列表转为 CapturedConversation（跨平台可单测）。"""
    platform = _WIN_PROCESS_MAP.get(process_name.strip().lower())
    if not platform:
        return None
    title = window_title.strip()
    if not title:
        return None
    messages = [
        ChatMessage(speaker=title, content=line.strip())
        for line in text_items
        if line and line.strip() and line.strip() != title
    ]
    if not messages:
        return None
    return CapturedConversation(
        platform=platform,
        external_id=None,
        display_name=title,
        messages=messages,
    )


class WindowsUIAAdapter(WindowCaptureAdapter):
    """Windows UI Automation 严格只读采集适配器（仅 Windows 运行时激活）。"""

    def capture_active_conversation(self) -> CapturedConversation | None:
        if sys.platform != "win32":
            return None
        try:
            import uiautomation as auto  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AccessibilityPermissionError(
                "Windows 模式 A 需要安装可选依赖 `uiautomation` 后启用只读窗口采集。"
            ) from exc

        ctrl = auto.GetForegroundControl()
        if ctrl is None:
            return None
        title = getattr(ctrl, "Name", "") or ""
        class_name = (getattr(ctrl, "ClassName", "") or "").lower()
        process_name = "wxwork.exe" if "wework" in class_name else "wechat.exe"
        items: list[str] = []
        for child, _depth in auto.WalkControl(ctrl, maxDepth=8):
            if getattr(child, "ControlTypeName", "") in {"ListItemControl", "TextControl"}:
                text_val = (getattr(child, "Name", "") or "").strip()
                if text_val:
                    items.append(text_val)
        return parse_windows_uia_lines(
            process_name=process_name,
            window_title=title,
            text_items=items,
        )
