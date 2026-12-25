"""合法聊天记录导出解析器与导入编排单测（v1.1.1）。

覆盖：
  - 微信多选复制文本（YYYY-MM-DD HH:MM:SS / HH:MM / YYYY/M/D HH:MM / 日期分隔行 / 多行消息）
  - 开放标准格式（.json / .csv / .html / .txt）与脚本标签安全剥离
  - self_names 归类 me/other、said_at 时区归一化与 speakers 去重保序
  - 分块切分、与两级降噪兼容、超限/空内容/畸形输入 AppError 错误码
  - 端到端 ingest_chat_export（自动落库 confirmed、纯水话降噪、跨用户 RLS 404）
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.api import sync as sync_api
from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.main import app
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import chat_export_parser as parser
from app.services import denoise, job_queue
from app.services import sync as sync_service
from app.services.vision import ModelReply, vision

# ── 纯单测（不依赖数据库） ──────────────────────────────────────────────────


def test_parse_self_names_variants() -> None:
    assert parser.parse_self_names(None) == []
    assert parser.parse_self_names("") == []
    assert parser.parse_self_names(["小美", "小美", "  店主  "]) == ["小美", "店主"]
    assert parser.parse_self_names('["小美", "店主"]') == ["小美", "店主"]
    assert parser.parse_self_names("小美, 店主，Alice") == ["小美", "店主", "Alice"]


def test_decode_export_content_limits_and_encodings() -> None:
    # UTF-8 BOM & GB18030
    assert parser.decode_export_content("\ufeff王姐: 你好".encode()) == "王姐: 你好"
    assert parser.decode_export_content("王姐: 喜欢白茶".encode("gb18030")) == "王姐: 喜欢白茶"

    # 空内容 -> 400 VALIDATION_ERROR
    with pytest.raises(AppError) as exc_empty:
        parser.decode_export_content("   \n\t  ")
    assert exc_empty.value.code == ErrorCode.VALIDATION_ERROR
    assert exc_empty.value.status_code == 400

    # 二进制含 NUL -> 400 VALIDATION_ERROR
    with pytest.raises(AppError) as exc_bin:
        parser.decode_export_content(b"\x89PNG\r\n\x1a\n\x00\x00")
    assert exc_bin.value.code == ErrorCode.VALIDATION_ERROR
    assert exc_bin.value.status_code == 400

    # 超 100,000 字 -> 413 FILE_TOO_LARGE
    with pytest.raises(AppError) as exc_chars:
        parser.decode_export_content("a" * (parser.MAX_EXPORT_CHARS + 1))
    assert exc_chars.value.code == ErrorCode.FILE_TOO_LARGE
    assert exc_chars.value.status_code == 413

    # 超 5MB 字节 -> 413 FILE_TOO_LARGE
    with pytest.raises(AppError) as exc_bytes:
        parser.decode_export_content(b"a" * (parser.MAX_EXPORT_BYTES + 1))
    assert exc_bytes.value.code == ErrorCode.FILE_TOO_LARGE
    assert exc_bytes.value.status_code == 413


def test_parse_wechat_multiselect_all_timestamp_formats() -> None:
    raw = """----- 2026-04-12 -----
王姐 2026-04-12 14:30:05
下周五公司 30 人下午茶预算 3000
总监对坚果过敏，记得别放腰果
主播小美 14:31
收到王姐，完全没问题！
王姐 2026/4/13 9:05
对了，我女儿 5 月 20 号生日
"""
    parsed = parser.parse_chat_export(raw, self_names=["主播小美"])
    assert parsed.source_format == "wechat_text"
    assert len(parsed.messages) == 3
    assert parsed.speakers == ["王姐", "主播小美"]

    m0, m1, m2 = parsed.messages
    assert m0.speaker == "王姐" and m0.role == "other"
    assert "预算 3000" in m0.content and "坚果过敏" in m0.content
    assert m0.said_at == datetime(2026, 4, 12, 6, 30, 5, tzinfo=UTC)

    # `HH:MM` 继承上一条日期 2026-04-12（北京时间 14:31 = UTC 06:31）
    assert m1.speaker == "主播小美" and m1.role == "me"
    assert m1.said_at == datetime(2026, 4, 12, 6, 31, 0, tzinfo=UTC)

    # `YYYY/M/D H:MM`（北京时间 2026-04-13 09:05 = UTC 01:05）
    assert m2.speaker == "王姐" and m2.role == "other"
    assert m2.said_at == datetime(2026, 4, 13, 1, 5, 0, tzinfo=UTC)


def test_parse_json_export_and_malformed() -> None:
    payload = """{
      "messages": [
        {"sender": "李总", "text": "我最爱喝老白茶", "timestamp": "2026-04-10T10:00:00+08:00"},
        {"sender": "店主", "text": "给您留着", "is_self": true, "timestamp": 1775786460}
      ]
    }"""
    parsed = parser.parse_chat_export(payload, filename="chat.json")
    assert parsed.source_format == "json"
    assert len(parsed.messages) == 2
    assert parsed.messages[0].role == "other"
    assert parsed.messages[0].said_at == datetime(2026, 4, 10, 2, 0, 0, tzinfo=UTC)
    assert parsed.messages[1].role == "me"
    assert parsed.messages[1].said_at is not None

    with pytest.raises(AppError) as exc_bad:
        parser.parse_chat_export("{broken json", source_format="json")
    assert exc_bad.value.code == ErrorCode.UNPROCESSABLE
    assert exc_bad.value.status_code == 422


def test_parse_csv_export_chinese_and_english_headers() -> None:
    csv_text = (
        "发送人,内容,时间\n"
        "陈姐,下周三去杭州出差，顺便带两盒龙井,2026-04-11 18:20:00\n"
        "小美,好的一定提前给您备好,2026-04-11 18:22:00\n"
    )
    parsed = parser.parse_chat_export(csv_text, filename="history.csv", self_names=["小美"])
    assert parsed.source_format == "csv"
    assert len(parsed.messages) == 2
    assert parsed.messages[0].role == "other"
    assert parsed.messages[1].role == "me"
    assert parsed.messages[0].said_at == datetime(2026, 4, 11, 10, 20, 0, tzinfo=UTC)

    # 缺少内容列 -> 422 UNPROCESSABLE
    with pytest.raises(AppError) as exc_bad:
        parser.parse_chat_export("foo,bar\n1,2\n", source_format="csv")
    assert exc_bad.value.code == ErrorCode.UNPROCESSABLE
    assert exc_bad.value.status_code == 422


def test_parse_html_export_strips_scripts_and_parses_table() -> None:
    html_text = """<!doctype html>
<html>
<head><title>Export</title><style>.x{color:red}</style></head>
<body>
<script>alert("xss")</script>
<table>
  <tr><th>时间</th><th>发送人</th><th>内容</th></tr>
  <tr><td>2026-04-12 20:00</td><td>赵哥</td><td>对海鲜过敏，聚餐别点虾</td></tr>
  <tr><td>2026-04-12 20:01</td><td>我</td><td>记下来了赵哥</td></tr>
</table>
</body>
</html>"""
    parsed = parser.parse_chat_export(html_text, filename="record.html")
    assert parsed.source_format == "html"
    assert len(parsed.messages) == 2
    assert parsed.messages[0].speaker == "赵哥"
    assert parsed.messages[0].role == "other"
    assert "海鲜过敏" in parsed.messages[0].content
    assert parsed.messages[1].role == "me"
    assert all("alert" not in m.content for m in parsed.messages)


def test_parse_invalid_source_format_raises_400() -> None:
    with pytest.raises(AppError) as exc:
        parser.parse_chat_export("你好", source_format="sqlite_db")
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
    assert exc.value.status_code == 400


def test_chunk_messages_respects_limits_and_denoise_compatibility() -> None:
    # 验证纯水话导出分块后能被第一级降噪正确识别
    noisy_export = "王姐 14:30\n好的\n小美 14:31\n谢谢\n"
    parsed_noisy = parser.parse_chat_export(noisy_export, self_names=["小美"])
    chunks_noisy = parser.chunk_messages(parsed_noisy.messages)
    assert len(chunks_noisy) == 1
    assert "[20" in chunks_noisy[0].text
    assert "我: 谢谢" in chunks_noisy[0].text
    is_noise, _ = denoise.is_pure_noise(chunks_noisy[0].text)
    assert is_noise is True

    # 验证多条消息按字数与条数上限正确分块
    many = [
        parser.ParsedMessage(
            speaker="王姐",
            role="other",
            content=f"第{i}条高价值偏好消息：喜欢老白茶和无糖点心",
            said_at=datetime(2026, 4, 12, 6, i % 60, tzinfo=UTC),
        )
        for i in range(15)
    ]
    chunks = parser.chunk_messages(many, max_chars=260, max_messages=5)
    assert len(chunks) >= 3
    assert sum(len(c.messages) for c in chunks) == 15
    assert all(len(c.messages) <= 5 for c in chunks)
    assert all(c.latest_said_at is not None for c in chunks)


async def test_asgi_chat_export_and_quick_ingest_request_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """脱离 DB 验证两条新路由的 JSON + multipart 解析、响应体结构与错误码处理。"""
    captured_export: dict[str, Any] = {}
    captured_quick: dict[str, Any] = {}

    async def fake_ingest_chat_export(
        session: Any,
        user_id: int,
        **kwargs: Any,
    ) -> parser.ChatExportIngestResult:
        captured_export.clear()
        captured_export.update(kwargs, user_id=user_id)
        return parser.ChatExportIngestResult(
            raw_input_ids=[101],
            chunk_count=1,
            message_count=2,
            speakers=["王姐", "小美"],
            extraction_ids=[501],
            auto_written=1,
            pending_confirmations=0,
            status="done",
        )

    async def fake_ingest_quick(
        session: Any,
        user_id: int,
        device: Any,
        **kwargs: Any,
    ) -> sync_service.QuickIngestResult:
        captured_quick.clear()
        captured_quick.update(kwargs, user_id=user_id)
        return sync_service.QuickIngestResult(
            raw_input_id=201,
            raw_input_ids=[201],
            status="pending",
            message_count=2,
            queued_targets=[201],
        )

    async def fake_drain(user_id: int) -> None:
        return None

    monkeypatch.setattr(parser, "ingest_chat_export", fake_ingest_chat_export)
    monkeypatch.setattr(sync_service, "ingest_quick", fake_ingest_quick)
    monkeypatch.setattr(job_queue, "drain_user_queue", fake_drain)

    async def _fake_user() -> CurrentUser:
        return CurrentUser(id=7, username="u7", role="member", display_name="u7")

    async def _fake_session() -> Any:
        yield SimpleNamespace()

    async def _fake_csrf() -> None:
        return None

    async def _fake_sync_ctx() -> Any:
        yield sync_api.SyncAuthContext(
            user_id=7,
            device=SimpleNamespace(id=9, sync_scope="all", auto_discover_new=True),  # type: ignore[arg-type]
            session=SimpleNamespace(),  # type: ignore[arg-type]
        )

    prev_overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_current_user] = _fake_user
    app.dependency_overrides[get_session] = _fake_session
    app.dependency_overrides[require_csrf] = _fake_csrf
    app.dependency_overrides[sync_api.sync_context] = _fake_sync_ctx

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            # 1. /api/ingest/chat-export JSON（含字符串 person_id 容错）
            r1 = await http.post(
                "/api/ingest/chat-export",
                json={
                    "content": "王姐 14:30\n喜欢白茶",
                    "person_id": "42",
                    "self_names": ["小美"],
                    "source_format": "wechat_text",
                },
            )
            assert r1.status_code == 200, r1.text
            assert r1.json() == {
                "data": {
                    "raw_input_ids": [101],
                    "chunk_count": 1,
                    "message_count": 2,
                    "speakers": ["王姐", "小美"],
                    "extraction_ids": [501],
                    "auto_written": 1,
                    "pending_confirmations": 0,
                    "status": "done",
                },
                "meta": {},
            }
            assert captured_export["person_id"] == 42
            assert captured_export["self_names"] == ["小美"]

            # 2. /api/ingest/chat-export multipart
            r2 = await http.post(
                "/api/ingest/chat-export",
                files={"file": ("wx.txt", "王姐 14:30\n喜欢白茶".encode(), "text/plain")},
                data={"self_names": '["小美"]', "person_id": ""},
            )
            assert r2.status_code == 200, r2.text
            assert captured_export["filename"] == "wx.txt"
            assert captured_export["person_id"] is None
            assert captured_export["self_names"] == ["小美"]

            # 3. /api/ingest/chat-export multipart >5MB -> 413 FILE_TOO_LARGE
            r3 = await http.post(
                "/api/ingest/chat-export",
                files={"file": ("big.txt", b"a" * (parser.MAX_EXPORT_BYTES + 10), "text/plain")},
            )
            assert r3.status_code == 413
            assert r3.json()["error"]["code"] == "FILE_TOO_LARGE"

            # 4. /api/sync/ingest-quick JSON
            r4 = await http.post(
                "/api/sync/ingest-quick",
                json={"text": "王姐 14:30\n喜欢白茶", "source": "desktop_hotkey"},
            )
            assert r4.status_code == 200, r4.text
            assert r4.json() == {
                "data": {
                    "raw_input_id": 201,
                    "raw_input_ids": [201],
                    "status": "pending",
                    "message_count": 2,
                },
                "meta": {},
            }
            assert captured_quick["source"] == "desktop_hotkey"

            # 5. /api/sync/ingest-quick multipart（image 字段）
            r5 = await http.post(
                "/api/sync/ingest-quick",
                files={"image": ("shot.png", b"\x89PNG\r\n\x1a\n1234", "image/png")},
                data={"source": "ios_shortcut", "person_id": "12"},
            )
            assert r5.status_code == 200, r5.text
            assert captured_quick["filename"] == "shot.png"
            assert captured_quick["person_id"] == 12
            assert captured_quick["source"] == "ios_shortcut"

            # 6. /api/sync/ingest-quick multipart >10MB -> 413 FILE_TOO_LARGE
            r6 = await http.post(
                "/api/sync/ingest-quick",
                files={
                    "file": (
                        "huge.bin",
                        b"a" * (sync_service.MAX_QUICK_FILE_BYTES + 10),
                        "application/octet-stream",
                    )
                },
            )
            assert r6.status_code == 413
            assert r6.json()["error"]["code"] == "FILE_TOO_LARGE"

            # 7. P1-4 回归：chat-export 与 ingest-quick 超大 JSON 请求体 -> 413 FILE_TOO_LARGE
            oversized_json = (
                '{"content":"' + ("a" * (parser.MAX_EXPORT_BYTES + 70000)) + '"}'
            ).encode("utf-8")
            r7 = await http.post(
                "/api/ingest/chat-export",
                content=oversized_json,
                headers={"content-type": "application/json"},
            )
            assert r7.status_code == 413
            assert r7.json()["error"]["code"] == "FILE_TOO_LARGE"

            oversized_quick_json = (
                '{"text":"' + ("a" * (parser.MAX_EXPORT_BYTES + 70000)) + '"}'
            ).encode("utf-8")
            r8 = await http.post(
                "/api/sync/ingest-quick",
                content=oversized_quick_json,
                headers={"content-type": "application/json"},
            )
            assert r8.status_code == 413
            assert r8.json()["error"]["code"] == "FILE_TOO_LARGE"

            # 8. P2-3 回归：JSON person_id <= 0 统一返回 400 VALIDATION_ERROR（与 multipart 一致）
            for bad_pid in (0, -1):
                r_exp_bad = await http.post(
                    "/api/ingest/chat-export",
                    json={"content": "王姐 14:30\n喜欢白茶", "person_id": bad_pid},
                )
                assert r_exp_bad.status_code == 400
                assert r_exp_bad.json()["error"]["code"] == "VALIDATION_ERROR"

                r_q_bad = await http.post(
                    "/api/sync/ingest-quick",
                    json={"text": "王姐 14:30\n喜欢白茶", "person_id": bad_pid},
                )
                assert r_q_bad.status_code == 400
                assert r_q_bad.json()["error"]["code"] == "VALIDATION_ERROR"
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev_overrides)


def test_parse_multiline_bracket_messages_and_ts_first_validation_and_chunk_boundary() -> None:
    """P1-3 & P2-4 回归：多行方括号消息保留、非法日期不误判、chunk 无 +1 偏差。"""
    # P1-3: 多行 [ts] speaker: content 续行不丢失
    bracket_text = (
        "[2026-04-12 14:30:05] 王姐: 第一行内容\n"
        "第二行补充：对坚果严重过敏\n"
        "第三行：喜欢老白茶\n"
        "[14:31] 小美: 收到\n"
        "明天给您寄样品\n"
    )
    parsed = parser.parse_chat_export(bracket_text, self_names=["小美"])
    assert parsed.source_format == "wechat_text"
    assert len(parsed.messages) == 2
    assert parsed.messages[0].speaker == "王姐"
    assert (
        parsed.messages[0].content
        == "第一行内容\n第二行补充：对坚果严重过敏\n第三行：喜欢老白茶"
    )
    assert parsed.messages[1].speaker == "小美"
    assert parsed.messages[1].role == "me"
    assert parsed.messages[1].content == "收到\n明天给您寄样品"

    # P2-4(a): _TS_FIRST_HEADER_RE 拒绝非法日期时间（如 2026-99-99 99:99）
    assert parser._match_wechat_header("2026-99-99 99:99 张三") is None
    assert parser._match_wechat_header("2026-04-12 14:30:05 张三") == (
        "张三",
        "2026-04-12 14:30:05",
    )

    # P2-4(b): chunk_messages 在 _emit() 后首行不带前导换行 +1 偏移
    # char_cap 最小 200：构造 3 条消息，每条格式化后恰好 100 字
    # `王姐: ` = 4 字符 -> 96 字符正文 => line 长度 = 100
    # 第 1 条 (100) + \n + 第 2 条 (100) = 201 > 200 -> emit chunk 1
    # 若存在 +1 偏差，chunk 2 的 buf_chars 会被记成 101，导致 101 + 1 + 98 = 200 刚好或 99 误拆！
    msg_a = parser.ParsedMessage(speaker="王姐", role="other", content="a" * 96)
    msg_b = parser.ParsedMessage(speaker="王姐", role="other", content="b" * 96)
    msg_c = parser.ParsedMessage(speaker="王姐", role="other", content="c" * 95)  # line len = 99
    # chunk 1: msg_a (100)
    # chunk 2: msg_b (100) + \n (1) + msg_c (99) == 200（正好等于上限，绝不应被误拆成 3 块）
    chunks = parser.chunk_messages([msg_a, msg_b, msg_c], max_chars=200)
    assert len(chunks) == 2
    assert len(chunks[1].messages) == 2
    assert len(chunks[1].text) == 200


# ── 数据库集成单测（含降噪、直写 confirmed、RLS 隔离） ────────────────────────


async def test_ingest_chat_export_pipeline_auto_write_and_denoise(
    two_users: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 ingest_chat_export：高价值自动落 confirmed、纯水话零模型调用、跨用户 person_id 404。"""
    from tests.conftest import rls_session

    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    user_a, user_b = two_users

    async with rls_session(user_a.id) as session:
        person_a = Person(user_id=user_a.id, nickname="王姐", status="confirmed")
        session.add(person_a)
        await session.flush()
        assert person_a.id is not None
        session.add(Relationship(user_id=user_a.id, person_id=person_a.id, circle="core"))
        await session.commit()
        pid_a = person_a.id

    extract_calls = 0

    async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
        nonlocal extract_calls
        extract_calls += 1
        return ModelReply(
            parsed={
                "is_chat": True,
                "person_id": pid_a,
                "segments": [
                    {
                        "speaker": "王姐",
                        "content": "对坚果严重过敏，平时偏爱老白茶",
                        "said_at": "2026-04-12T14:30:05+08:00",
                    }
                ],
                "facts": [
                    {
                        "content": "对坚果严重过敏",
                        "category": "taboo",
                        "layer": "meta",
                        "confidence": 0.96,
                        "evidence": "对坚果严重过敏",
                    }
                ],
                "events": [],
                "ledgers": [],
            },
            raw='{"ok": true}',
            model="fake-deepseek",
            provider="deepseek",
        )

    monkeypatch.setattr(vision, "extract", fake_extract)

    # 1. 高价值微信多选复制文本 -> 自动抽取并直写 confirmed
    wx_text = "王姐 2026-04-12 14:30:05\n对坚果严重过敏，平时偏爱老白茶\n小美 14:31\n收到记下了"
    async with rls_session(user_a.id) as session:
        res = await parser.ingest_chat_export(
            session,
            user_a.id,
            content=wx_text,
            person_id=pid_a,
            self_names=["小美"],
        )
        assert res.status == "done"
        assert res.chunk_count == 1
        assert res.message_count == 2
        assert res.speakers == ["王姐", "小美"]
        assert len(res.raw_input_ids) == 1
        assert len(res.extraction_ids) == 1
        assert res.auto_written >= 1
        assert res.pending_confirmations == 0
        assert extract_calls == 1

        facts = (
            await session.execute(select(Fact).where(Fact.person_id == pid_a))
        ).scalars().all()
        assert any(f.status == "confirmed" and "坚果" in f.content for f in facts)

    # 2. 纯水话聊天记录 -> 第一级降噪跳过，不新增模型调用
    async with rls_session(user_a.id) as session:
        res_noise = await parser.ingest_chat_export(
            session,
            user_a.id,
            content="王姐 14:40\n好的\n小美 14:41\n谢谢",
            person_id=pid_a,
            self_names=["小美"],
        )
        assert res_noise.status == "denoised"
        assert res_noise.auto_written == 0
        assert extract_calls == 1  # 未再次调用模型

    # 3. 跨用户 RLS 隔离：user_b 传入 user_a 的 person_id 必须 404，且查不到 user_a 的 raw_inputs
    async with rls_session(user_b.id) as session:
        with pytest.raises(AppError) as exc_rls:
            await parser.ingest_chat_export(
                session,
                user_b.id,
                content=wx_text,
                person_id=pid_a,
            )
        assert exc_rls.value.code == ErrorCode.NOT_FOUND
        assert exc_rls.value.status_code == 404
        rows_b = (await session.execute(select(RawInput))).scalars().all()
        assert rows_b == []
