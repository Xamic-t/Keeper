"""模式 A 窗口只读采集抽象基类与异常定义。"""

from abc import ABC, abstractmethod

from keeper_sync.models import CapturedConversation


class AccessibilityPermissionError(Exception):
    """缺少操作系统辅助功能权限时抛出，托盘据此标黄并给中文引导。"""


class WindowCaptureAdapter(ABC):
    """严格只读的窗口采集协议：只读前台聊天窗口纯文本，绝不发送任何输入事件。"""

    @abstractmethod
    def capture_active_conversation(self) -> CapturedConversation | None:
        """读取当前前台个人微信/企微聊天窗口；非目标窗口时返回 None。"""
