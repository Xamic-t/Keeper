"""Batch M6b 单测：Windows 模式 B 本地聊天库只读增量扫描 + 微信版本变化熔断器（mock SQLite 夹具）。"""

import hashlib
import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import httpx

from keeper_sync.adapters.windows_local_db import (
    CIRCUIT_BREAKER_NOTICE,
    WindowsLocalDbScanner,
)
from keeper_sync.client import SyncApiClient
from keeper_sync.engine import SyncEngine
from keeper_sync.models import CaptureMode, SyncConfig, TrayStatus
from keeper_sync.store import LocalStore


def _create_mock_wechat_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE Contact (
            UserName TEXT PRIMARY KEY,
            Remark TEXT,
            NickName TEXT
        );
        CREATE TABLE MSG (
            localId INTEGER PRIMARY KEY,
            Type INTEGER NOT NULL,
            CreateTime INTEGER NOT NULL,
            StrTalker TEXT NOT NULL,
            StrContent TEXT NOT NULL,
            IsSender INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO Contact (UserName, Remark, NickName) VALUES
            ('wxid_wangjie', '王姐', '王女士'),
            ('wxid_mom', '妈妈', '老妈'),
            ('10086@chatroom', '大群', '烘焙交流群');
        INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) VALUES
            (1, 1, 1765610000, 'wxid_wangjie', '下周五公司团建需要30份低糖巴斯克', 0),
            (2, 3, 1765610010, 'wxid_wangjie', '[图片二进制占位，非纯文本应跳过]', 0),
            (3, 1, 1765610020, 'wxid_mom', '晚上回家吃饭', 0),
            (4, 1, 1765610030, '10086@chatroom', '群里发个接龙', 0);
        """
    )
    conn.commit()
    conn.close()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_mode_b_readonly_incremental_scan_and_zero_mutation() -> None:
    """模式 B 严格只读：不改动源文件字节；跳群聊与黑名单；水位持久化只推增量。"""
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_m6b_"))
    try:
        db_file = tmp / "MSG0.db"
        _create_mock_wechat_db(db_file)
        before_hash = _file_sha256(db_file)

        pushed: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/sync/whitelist":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "sync_scope": "core_only",
                            "auto_discover_new": False,
                            "items": [
                                {
                                    "person_id": 10,
                                    "nickname": "王姐",
                                    "aliases": [],
                                    "platform_ids": {"wechat": "wxid_wangjie"},
                                    "circle": "core",
                                }
                            ],
                        }
                    },
                )
            if request.url.path == "/api/sync/messages":
                pushed.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "scanned": 1,
                            "duplicated": 0,
                            "denoised": 0,
                            "pending_created": 1,
                        }
                    },
                )
            return httpx.Response(404)

        store = LocalStore(tmp / "state.db")
        store.save_config(
            SyncConfig(
                server_url="http://mock.keeper",
                device_token="ks_1_" + "c" * 48,
                mode=CaptureMode.MODE_B.value,
                blacklist=["妈妈"],
                block_group_chats=True,
                mode_b_db_path=str(db_file),
            )
        )
        engine = SyncEngine(
            store,
            client_factory=lambda u, t: SyncApiClient(u, t, transport=httpx.MockTransport(handler)),
        )

        # 第一次扫描：仅核心圈王姐的 Type=1 文本上传；妈妈(黑名单)和大群(群聊)全部本地拦截
        outcomes_1 = engine.run_mode_b_scan_once()
        assert len(pushed) == 1
        assert pushed[0]["display_name"] == "王姐"
        assert len(pushed[0]["messages"]) == 1
        assert "30份低糖巴斯克" in pushed[0]["messages"][0]["content"]
        assert any(o.status == "blocked_local" for o in outcomes_1)
        assert engine.tray_status == TrayStatus.GREEN

        # 验证源文件零改动（严格只读 copy-on-read + mode=ro）
        assert _file_sha256(db_file) == before_hash

        # 第二次扫描无新消息：水位游标拦住，0 新增 HTTP 请求
        engine.run_mode_b_scan_once()
        assert len(pushed) == 1

        # 写入新消息 localId=5 → 第三次扫描仅增量上传 localId=5
        conn = sqlite3.connect(str(db_file))
        conn.execute(
            "INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) "
            "VALUES (5, 1, 1765610999, 'wxid_wangjie', '记住总监坚果过敏', 0)"
        )
        conn.commit()
        conn.close()

        engine.run_mode_b_scan_once()
        assert len(pushed) == 2
        assert len(pushed[1]["messages"]) == 1
        assert pushed[1]["messages"][0]["content"] == "记住总监坚果过敏"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mode_b_version_change_circuit_breaker_halts_retries() -> None:
    """模拟微信升级改表结构 → 立即熔断、标黄、精确中文提示、停止重试；切回模式 A 恢复。"""
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_m6b_cb_"))
    try:
        upgraded_db = tmp / "MSG_v4_changed.db"
        conn = sqlite3.connect(str(upgraded_db))
        conn.execute("CREATE TABLE NewWeChatMsgV4 (id INTEGER PRIMARY KEY, body TEXT)")
        conn.commit()
        conn.close()

        store = LocalStore(tmp / "state.db")
        store.save_config(
            SyncConfig(
                server_url="http://mock.keeper",
                device_token="ks_1_" + "d" * 48,
                mode=CaptureMode.MODE_B.value,
                mode_b_db_path=str(upgraded_db),
            )
        )
        engine = SyncEngine(store)

        scan_calls = 0

        class CountingScanner(WindowsLocalDbScanner):
            def scan_incremental(self, **kwargs: Any) -> list[Any]:
                nonlocal scan_calls
                scan_calls += 1
                return super().scan_incremental(**kwargs)

        scanner = CountingScanner(upgraded_db)

        # 第一次扫描触发结构校验失败 → 立即熔断
        out1 = engine.run_mode_b_scan_once(scanner=scanner)
        assert scan_calls == 1
        assert out1[0].status == "error" and out1[0].reason == "schema_version_mismatch"
        assert engine.circuit_broken is True
        assert engine.tray_status == TrayStatus.YELLOW
        assert engine.notice == CIRCUIT_BREAKER_NOTICE

        # 后续定时/手动调用立即短路，不再触碰微信库（0 重试、0 弹窗轰炸）
        out2 = engine.run_mode_b_scan_once(scanner=scanner)
        assert scan_calls == 1
        assert out2[0].status == "idle" and out2[0].reason == "circuit_broken"

        # 用户切回模式 A → 自动解除熔断并恢复正常状态
        cfg = engine.config
        cfg.mode = CaptureMode.MODE_A.value
        engine.update_config(cfg)
        assert engine.circuit_broken is False
        assert engine.tray_status == TrayStatus.GREEN
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mode_b_passes_persisted_watermarks_to_scan_incremental() -> None:
    """回归测试：run_mode_b_scan_once 必须将持久化数值水位传入 scan_incremental(watermarks=...)。"""
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_m6b_wm_"))
    try:
        db_file = tmp / "MSG0.db"
        _create_mock_wechat_db(db_file)

        pushed: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/sync/whitelist":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "sync_scope": "core_only",
                            "auto_discover_new": False,
                            "items": [
                                {
                                    "person_id": 10,
                                    "nickname": "王姐",
                                    "aliases": [],
                                    "platform_ids": {"wechat": "wxid_wangjie"},
                                    "circle": "core",
                                }
                            ],
                        }
                    },
                )
            if request.url.path == "/api/sync/messages":
                pushed.append(json.loads(request.content.decode("utf-8")))
                return httpx.Response(
                    200,
                    json={"data": {"scanned": 1, "duplicated": 0, "denoised": 0, "pending_created": 1}},
                )
            return httpx.Response(404)

        store = LocalStore(tmp / "state.db")
        # 模拟同时存在 Mode A 的非数字指纹游标，验证不会被误当成 int 崩溃
        store.set_watermark("wechat:wxid_mode_a_hex", "a1b2c3d4deadbeef")
        store.save_config(
            SyncConfig(
                server_url="http://mock.keeper",
                device_token="ks_1_" + "e" * 48,
                mode=CaptureMode.MODE_B.value,
                blacklist=["妈妈"],
                block_group_chats=True,
                mode_b_db_path=str(db_file),
            )
        )
        engine = SyncEngine(
            store,
            client_factory=lambda u, t: SyncApiClient(u, t, transport=httpx.MockTransport(handler)),
        )

        received_watermarks: list[dict[str, int] | None] = []

        class SpyScanner(WindowsLocalDbScanner):
            def scan_incremental(
                self,
                *,
                watermarks: dict[str, int] | None = None,
                max_rows: int = 500,
            ) -> list[Any]:
                received_watermarks.append(dict(watermarks) if watermarks is not None else None)
                return super().scan_incremental(watermarks=watermarks, max_rows=max_rows)

        scanner = SpyScanner(db_file)

        # 第一次扫描：无数值水位，传入空 dict（跳过非数字指纹游标）
        engine.run_mode_b_scan_once(scanner=scanner)
        assert received_watermarks[0] == {}
        assert len(pushed) == 1

        # 第二次扫描：必须透传持久化后的水位 {"wechat:wxid_wangjie": 1}
        engine.run_mode_b_scan_once(scanner=scanner)
        assert received_watermarks[1] == {"wechat:wxid_wangjie": 1}
        assert len(pushed) == 1

        # 写入 localId=5 后第三次扫描：仍带水位 1，推送后推进到 5
        conn = sqlite3.connect(str(db_file))
        conn.execute(
            "INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) "
            "VALUES (5, 1, 1765610999, 'wxid_wangjie', '周六确认地址', 0)"
        )
        conn.commit()
        conn.close()

        engine.run_mode_b_scan_once(scanner=scanner)
        assert received_watermarks[2] == {"wechat:wxid_wangjie": 1}
        assert len(pushed) == 2

        engine.run_mode_b_scan_once(scanner=scanner)
        assert received_watermarks[3] == {"wechat:wxid_wangjie": 5}
        assert len(pushed) == 2
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mode_b_scan_incremental_advances_past_max_rows_with_watermarks() -> None:
    """超过 max_rows 历史消息时，凭 watermarks 仍能持续扫出更新的增量消息。"""
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_m6b_page_"))
    try:
        db_file = tmp / "MSG_many.db"
        conn = sqlite3.connect(str(db_file))
        conn.executescript(
            """
            CREATE TABLE Contact (UserName TEXT PRIMARY KEY, Remark TEXT, NickName TEXT);
            CREATE TABLE MSG (
                localId INTEGER PRIMARY KEY,
                Type INTEGER NOT NULL,
                CreateTime INTEGER NOT NULL,
                StrTalker TEXT NOT NULL,
                StrContent TEXT NOT NULL,
                IsSender INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO Contact (UserName, Remark, NickName) VALUES ('wxid_wangjie', '王姐', '王女士');
            """
        )
        for i in range(1, 8):
            conn.execute(
                "INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) "
                "VALUES (?, 1, ?, 'wxid_wangjie', ?, 0)",
                (i, 1765610000 + i * 10, f"第{i}条消息"),
            )
        conn.commit()
        conn.close()

        scanner = WindowsLocalDbScanner(db_file)
        batch1 = scanner.scan_incremental(watermarks={}, max_rows=3)
        assert [m.msg_id for m in batch1[0].messages] == ["1", "2", "3"]

        batch2 = scanner.scan_incremental(watermarks={"wechat:wxid_wangjie": 3}, max_rows=3)
        assert [m.msg_id for m in batch2[0].messages] == ["4", "5", "6"]

        batch3 = scanner.scan_incremental(watermarks={"wechat:wxid_wangjie": 6}, max_rows=3)
        assert [m.msg_id for m in batch3[0].messages] == ["7"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mode_b_group_chat_history_does_not_starve_dm_max_rows() -> None:
    """P2-7 回归：历史 @chatroom 群聊消息超过 max_rows 时，不得饿死更新的 1v1 单聊消息。"""
    tmp = Path(tempfile.mkdtemp(prefix="keeper_sync_m6b_group_"))
    try:
        db_file = tmp / "MSG_group_flood.db"
        conn = sqlite3.connect(str(db_file))
        conn.executescript(
            """
            CREATE TABLE Contact (UserName TEXT PRIMARY KEY, Remark TEXT, NickName TEXT);
            CREATE TABLE MSG (
                localId INTEGER PRIMARY KEY,
                Type INTEGER NOT NULL,
                CreateTime INTEGER NOT NULL,
                StrTalker TEXT NOT NULL,
                StrContent TEXT NOT NULL,
                IsSender INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO Contact (UserName, Remark, NickName) VALUES
                ('10086@chatroom', '大群', '测试群'),
                ('wxid_wangjie', '王姐', '王女士');
            """
        )
        for i in range(1, 121):
            conn.execute(
                "INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) "
                "VALUES (?, 1, ?, '10086@chatroom', ?, 0)",
                (i, 1765610000 + i, f"群消息 {i}"),
            )
        conn.execute(
            "INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) "
            "VALUES (121, 1, 1765620001, 'wxid_wangjie', '单聊新消息1', 0)"
        )
        conn.execute(
            "INSERT INTO MSG (localId, Type, CreateTime, StrTalker, StrContent, IsSender) "
            "VALUES (122, 1, 1765620002, 'wxid_wangjie', '单聊新消息2', 0)"
        )
        conn.commit()
        conn.close()

        scanner = WindowsLocalDbScanner(db_file)
        convs = scanner.scan_incremental(watermarks={}, max_rows=50)
        dm_convs = [c for c in convs if not c.is_group]
        assert len(dm_convs) == 1
        assert dm_convs[0].external_id == "wxid_wangjie"
        assert [m.msg_id for m in dm_convs[0].messages] == ["121", "122"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
