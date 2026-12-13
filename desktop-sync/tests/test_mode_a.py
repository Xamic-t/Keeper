"""Batch M6a 单测：指纹防重、本地黑名单与群聊拦截、白名单过滤、水位持久化、断网续传、权限/吊销状态灯与本地 UI。"""

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import httpx

from keeper_sync.adapters.base import AccessibilityPermissionError, WindowCaptureAdapter
from keeper_sync.adapters.macos_ax import parse_macos_ax_output
from keeper_sync.adapters.windows_uia import parse_windows_uia_lines
from keeper_sync.client import SyncApiClient
from keeper_sync.engine import SyncEngine
from keeper_sync.filters import compute_batch_fingerprint, is_group_conversation
from keeper_sync.models import (
    CapturedConversation,
    ChatMessage,
    SyncConfig,
    TrayStatus,
)
from keeper_sync.store import LocalStore
from keeper_sync.tray import make_status_icon
from keeper_sync.ui_server import start_ui_server


class StubAdapter(WindowCaptureAdapter):
    def __init__(self, conv: CapturedConversation | None = None, error: Exception | None = None):
        self.conv = conv
        self.error = error

    def capture_active_conversation(self) -> CapturedConversation | None:
        if self.error is not None:
            raise self.error
        return self.conv


def _make_store() -> tuple[LocalStore, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_m6a_"))
    return LocalStore(tmp / "state.db"), tmp


def test_fingerprint_determinism_and_group_detection() -> None:
    msgs = [
        ChatMessage(speaker="王姐", content="下周团建要30盒无糖点心", said_at="2026-12-13T10:00:00Z"),
        ChatMessage(speaker="我", content="  好的  收到 ", said_at="2026-12-13T10:01:00Z"),
    ]
    fp1 = compute_batch_fingerprint("wechat", "wxid_wj", "王姐", msgs)
    fp2 = compute_batch_fingerprint("wechat", "wxid_wj", "王姐", msgs)
    assert fp1 == fp2 and len(fp1) == 48

    assert is_group_conversation(
        CapturedConversation("wechat", "12345@chatroom", "烘焙群", msgs)
    )
    assert is_group_conversation(
        CapturedConversation("wechat", None, "内部工作群(18)", msgs)
    )
    assert not is_group_conversation(
        CapturedConversation("wechat", "wxid_wj", "王姐", msgs)
    )


def test_local_blacklist_group_block_whitelist_and_dedup_never_leave_machine() -> None:
    """黑名单与群聊绝不发出 HTTP 请求；同批同步两次仅发 1 次；401 吊销标红。"""
    store, tmp = _make_store()
    try:
        pushed_payloads: list[dict[str, Any]] = []
        revoked = {"flag": False}

        def handler(request: httpx.Request) -> httpx.Response:
            if revoked["flag"]:
                return httpx.Response(401, json={"error": {"code": "UNAUTHENTICATED"}})
            if request.url.path == "/api/sync/whitelist":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "sync_scope": "core_only",
                            "auto_discover_new": False,
                            "items": [
                                {
                                    "person_id": 1,
                                    "nickname": "王姐",
                                    "aliases": ["王总"],
                                    "platform_ids": {"wechat": "wxid_wj"},
                                    "circle": "core",
                                }
                            ],
                        }
                    },
                )
            if request.url.path == "/api/sync/messages":
                body = json.loads(request.content.decode("utf-8"))
                pushed_payloads.append(body)
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "scanned": 1,
                            "duplicated": 0,
                            "denoised": 0,
                            "pending_created": 2,
                            "skipped": 0,
                        }
                    },
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        cfg = SyncConfig(
            server_url="http://mock.keeper",
            device_token="ks_1_" + "a" * 48,
            blacklist=["妈妈", "wxid_family"],
            block_group_chats=True,
        )
        store.save_config(cfg)
        engine = SyncEngine(
            store,
            client_factory=lambda u, t: SyncApiClient(u, t, transport=transport),
        )

        # 1. 黑名单亲友：本地直接拦截，0 HTTP 请求
        out_bl = engine.process_conversation(
            CapturedConversation(
                "wechat", "wxid_family", "妈妈", [ChatMessage("妈妈", "晚上回家吃饭")]
            ),
            refresh_wl=True,
        )
        assert out_bl.status == "blocked_local" and out_bl.reason == "blacklisted_locally"
        assert len(pushed_payloads) == 0

        # 2. 群聊默认拦截，0 HTTP 请求
        out_grp = engine.process_conversation(
            CapturedConversation(
                "wechat", "999@chatroom", "客户大群(56)", [ChatMessage("某人", "大家好")]
            ),
            refresh_wl=True,
        )
        assert out_grp.status == "blocked_local" and out_grp.reason == "group_chat_blocked"
        assert len(pushed_payloads) == 0

        # 3. 核心圈单聊连续同步 2 次：第 1 次推送成功，第 2 次水位/指纹去重，仅发 1 份
        conv_core = CapturedConversation(
            "wechat",
            "wxid_wj",
            "王姐",
            [ChatMessage("王姐", "下周团建要30盒无糖巴斯克", msg_id="101")],
        )
        r1 = engine.process_conversation(conv_core, refresh_wl=True)
        r2 = engine.process_conversation(conv_core, refresh_wl=False)
        assert r1.status == "synced" and r1.pending_created == 2
        assert r2.status == "duplicate"
        assert len(pushed_payloads) == 1
        assert engine.tray_status == TrayStatus.GREEN

        # 4. 模拟重启后新建 engine：水位游标从 SQLite 持久化恢复，老消息仍不重复推送
        engine_restarted = SyncEngine(
            store,
            client_factory=lambda u, t: SyncApiClient(u, t, transport=transport),
        )
        r3 = engine_restarted.process_conversation(conv_core, refresh_wl=True)
        assert r3.status == "duplicate"
        assert len(pushed_payloads) == 1

        # 5. 新增一条 msg_id=102，仅增量推送 102
        conv_next = CapturedConversation(
            "wechat",
            "wxid_wj",
            "王姐",
            [
                ChatMessage("王姐", "下周团建要30盒无糖巴斯克", msg_id="101"),
                ChatMessage("王姐", "记住总监坚果过敏", msg_id="102"),
            ],
        )
        r4 = engine_restarted.process_conversation(conv_next, refresh_wl=False)
        assert r4.status == "synced"
        assert len(pushed_payloads) == 2
        assert len(pushed_payloads[1]["messages"]) == 1
        assert pushed_payloads[1]["messages"][0]["content"] == "记住总监坚果过敏"

        # 6. 手机端远程吊销令牌 → 立刻切红灯并给出重绑提示
        revoked["flag"] = True
        conv_after_revoke = CapturedConversation(
            "wechat",
            "wxid_wj",
            "王姐",
            [ChatMessage("王姐", "再补一盒", msg_id="103")],
        )
        r5 = engine_restarted.process_conversation(conv_after_revoke, refresh_wl=False)
        assert r5.status == "error"
        assert engine_restarted.tray_status == TrayStatus.RED
        assert "吊销" in engine_restarted.notice
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_offline_queue_retry_accessibility_warning_and_ui_server() -> None:
    """断网自动入队列并在恢复后自动续传；缺辅助功能权限标黄；本地 3 屏配置页可正常读写。"""
    store, tmp = _make_store()
    try:
        online = {"ok": False}
        received: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/sync/whitelist":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "sync_scope": "all",
                            "auto_discover_new": True,
                            "items": [],
                        }
                    },
                )
            if request.url.path == "/api/sync/messages":
                if not online["ok"]:
                    return httpx.Response(503)
                received.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(
                    200,
                    json={"data": {"scanned": 1, "duplicated": 0, "denoised": 0, "pending_created": 1}},
                )
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        store.save_config(
            SyncConfig(server_url="http://mock.keeper", device_token="ks_1_" + "b" * 48)
        )
        engine = SyncEngine(
            store,
            adapter=StubAdapter(
                error=AccessibilityPermissionError("未获得 macOS 辅助功能权限，请在系统设置开启")
            ),
            client_factory=lambda u, t: SyncApiClient(u, t, transport=transport),
        )

        # 缺辅助功能权限 → 标黄并给中文引导
        perm_out = engine.capture_and_sync_once()
        assert perm_out.status == "error"
        assert engine.tray_status == TrayStatus.YELLOW
        assert "辅助功能权限" in engine.notice

        # 断网推送 → 入离线队列
        engine.refresh_whitelist()
        conv = CapturedConversation(
            "wecom", "wm_01", "企微大客", [ChatMessage("企微大客", "需要20份中秋礼盒", msg_id="1")]
        )
        q_out = engine.process_conversation(conv)
        assert q_out.status == "queued"
        assert store.retry_queue_size() == 1
        assert len(received) == 0

        # 恢复联网 → 自动续传清空队列并转绿灯
        online["ok"] = True
        flushed = engine.flush_retry_queue()
        assert flushed == 1
        assert store.retry_queue_size() == 0
        assert len(received) == 1
        assert engine.tray_status == TrayStatus.GREEN

        # 托盘状态图标绘制 + 解析器跨平台验证
        assert make_status_icon(TrayStatus.GREEN).size == (64, 64)
        parsed_mac = parse_macos_ax_output("WeChat\n王姐\n---\n王姐\n帮我留两盒无糖巴斯克")
        assert parsed_mac is not None and parsed_mac.display_name == "王姐"
        parsed_win = parse_windows_uia_lines(
            process_name="WeChat.exe",
            window_title="陈总",
            text_items=["陈总", "下周五公司茶歇预算3000"],
        )
        assert parsed_win is not None and parsed_win.platform == "wechat"

        # 本地 3 屏配置页冒烟验证
        server, _ = start_ui_server(engine, host="127.0.0.1", port=0)
        try:
            port = server.server_address[1]
            with httpx.Client(timeout=5.0) as http:
                html_resp = http.get(f"http://127.0.0.1:{port}/")
                assert html_resp.status_code == 200 and "Keeper 桌面只读同步助手" in html_resp.text
                state_resp = http.get(f"http://127.0.0.1:{port}/api/state")
                assert state_resp.status_code == 200
                # 绝不回显明文令牌
                assert state_resp.json()["config"]["device_token"] == ""
                assert state_resp.json()["config"]["has_token"] is True
        finally:
            server.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
