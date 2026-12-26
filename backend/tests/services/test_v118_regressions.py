"""Keeper v1.1.8 审查修复回归单测（纯单元测试，支持 `--noconftest` 无数据库直跑）。"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.clock import BUSINESS_TZ
from app.core.errors import AppError, ErrorCode
from app.jobs import daily as daily_job
from app.models.notification import NotificationChannel
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import notify as notify_service
from app.services import person_batch as batch_service
from app.services import slo as slo_service


def test_clawbot_allowlist_excludes_wecom_domain() -> None:
    """P2: qyapi.weixin.qq.com 不得出现在 ClawBot 官方白名单中。"""
    assert "qyapi.weixin.qq.com" not in notify_service.CLAWBOT_HOST_ALLOWLIST
    with pytest.raises(AppError) as exc_info:
        notify_service.validate_clawbot_url("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x")
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


def test_clawbot_storage_normalization_and_detection() -> None:
    """P1: 不加迁移的前提下，ClawBot 以 kind='wecom'+provider='clawbot' 持久化并可被识别。"""
    stored_kind, stored_cfg = notify_service.normalize_channel_for_storage(
        "clawbot", {"webhook": "https://api.clawbot.qq.com/v1/notify", "token": "t"}
    )
    assert stored_kind == "wecom"
    assert stored_cfg["provider"] == "clawbot"

    ch_compat = NotificationChannel(
        id=1, user_id=1, kind=stored_kind, name="ClawBot", config=stored_cfg, priority=1
    )
    ch_legacy = NotificationChannel(
        id=2, user_id=1, kind="clawbot", name="ClawBotLegacy", config={"token": "t"}, priority=2
    )
    ch_wecom = NotificationChannel(
        id=3,
        user_id=1,
        kind="wecom",
        name="企微",
        config={"webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x"},
        priority=3,
    )
    assert notify_service.is_clawbot_channel(ch_compat) is True
    assert notify_service.is_clawbot_channel(ch_legacy) is True
    assert notify_service.is_clawbot_channel(ch_wecom) is False


@pytest.mark.parametrize(
    ("response_json", "expected"),
    [
        ({"errcode": 0}, True),
        ({"errcode": 40001}, False),
        ({"errcode": "not-an-int"}, False),
        ({"code": 200}, True),
        ({"code": 0}, True),
        ({"code": 500}, False),
        ({"ok": True}, True),
        ({"ok": False}, False),
        ({"ok": "true"}, False),
        ({"success": True}, True),
        ({}, False),
        ({"error": "unauthorized"}, False),
    ],
)
def test_clawbot_fail_closed_response_handling_and_async_dns(
    monkeypatch: pytest.MonkeyPatch,
    response_json: dict[str, Any],
    expected: bool,
) -> None:
    """P2: _send_clawbot 必须 fail-closed 判定 HTTP 200 响应体，并经 asyncio.to_thread 解析 DNS。"""
    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _spy_to_thread(func: Any, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def post(self, *args: Any, **kwargs: Any) -> httpx.Response:
            return httpx.Response(200, json=response_json)

    monkeypatch.setattr(notify_service.asyncio, "to_thread", _spy_to_thread)
    monkeypatch.setattr(
        "app.services.settings.assert_safe_resolved_ips",
        lambda host, port=443: ["1.2.3.4"],
    )
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    channel = NotificationChannel(
        id=9,
        user_id=1,
        kind="wecom",
        name="ClawBot",
        config={
            "provider": "clawbot",
            "webhook": "https://api.clawbot.qq.com/v1/notify",
            "token": "tok",
        },
        priority=1,
    )
    msg = notify_service.Outgoing(title="t", markdown="m", text="t")
    ok = asyncio.run(notify_service.send_via(channel, msg))
    assert ok is expected
    assert to_thread_calls, "DNS 解析必须通过 asyncio.to_thread 异步执行"


def test_dnd_queue_persists_to_disk_and_scheduler_flush_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1: 勿扰队列落盘跨调用持久化，且 jobs.daily.flush_dnd_deferred 可冲刷到期消息。"""
    tmp_dir = tempfile.mkdtemp(prefix="keeper_dnd_test_")
    try:
        queue_path = Path(tmp_dir) / "dnd_deferred_queue.json"
        monkeypatch.setattr(notify_service, "_DND_QUEUE_FILE", queue_path)

        night_local = datetime(2026, 12, 25, 23, 30, tzinfo=BUSINESS_TZ)
        morning_local = datetime(2026, 12, 26, 9, 0, tzinfo=BUSINESS_TZ)
        msg = notify_service.Outgoing(title="夜间暂存", markdown="m", text="t")

        sent_titles: list[str] = []
        fake_channel = NotificationChannel(
            id=1,
            user_id=42,
            kind="wecom",
            name="ClawBot",
            config={
                "provider": "clawbot",
                "token": "tok",
                "dnd_start": "22:00",
                "dnd_end": "08:00",
            },
            priority=1,
        )

        async def _fake_effective(session: object, user_id: int) -> list[NotificationChannel]:
            return [fake_channel]

        async def _fake_send(
            channel: NotificationChannel, message: notify_service.Outgoing
        ) -> bool:
            sent_titles.append(message.title)
            return True

        monkeypatch.setattr(notify_service, "effective_channels", _fake_effective)
        monkeypatch.setattr(notify_service, "send_via", _fake_send)

        res = asyncio.run(notify_service.push(object(), 42, msg, now=night_local))  # type: ignore[arg-type]
        assert res is None
        assert queue_path.exists()
        assert notify_service.list_deferred_user_ids() == [42]
        assert notify_service.peek_deferred_count(42) == 1

        # 模拟重启后进程直接通过 jobs.daily.flush_dnd_deferred 冲刷
        @asynccontextmanager
        async def _fake_scoped(uid: int):
            yield object()

        real_flush = notify_service.flush_deferred

        async def _flush_morning(session: Any, uid: int) -> int:
            return await real_flush(session, uid, now=morning_local)

        monkeypatch.setattr(daily_job, "scoped_session", _fake_scoped)
        monkeypatch.setattr(notify_service, "flush_deferred", _flush_morning)

        flushed = asyncio.run(daily_job.flush_dnd_deferred())
        assert flushed == 1
        assert sent_titles == ["夜间暂存"]
        assert notify_service.peek_deferred_count(42) == 0
        assert not queue_path.exists()
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_merge_persons_locks_ascending_and_surfaces_dropped_tags_and_note_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1/P2: merge_persons 先按升序 ID 加 FOR UPDATE 行锁，并显式返回溢出标签与备注截断标记。"""
    captured_sql: list[str] = []

    p_primary = Person(
        id=20,
        user_id=1,
        nickname="主档案",
        persona_tags=[f"标签{i}" for i in range(10)],
        note="A" * 1500,
        status="confirmed",
    )
    p_dup = Person(
        id=10,
        user_id=1,
        nickname="重复档案",
        persona_tags=[f"副标签{i}" for i in range(5)],
        note="B" * 1000,
        status="confirmed",
    )
    rel_primary = Relationship(id=1, user_id=1, person_id=20, circle="pool", stage="new")
    rel_dup = Relationship(id=2, user_id=1, person_id=10, circle="core", stage="familiar")

    class _FakeResult:
        def __init__(self, rows: list[Any] | None = None, scalar: Any = None, rowcount: int = 0):
            self._rows = rows or []
            self._scalar = scalar
            self.rowcount = rowcount

        def scalars(self) -> _FakeResult:
            return self

        def all(self) -> list[Any]:
            return self._rows

        def scalar_one_or_none(self) -> Any:
            return self._scalar

    class _FakeSession:
        def __init__(self) -> None:
            self._rel_calls = 0

        async def execute(self, stmt: Any) -> _FakeResult:
            sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
            captured_sql.append(sql)
            upper = sql.upper()
            if "FROM PERSONS" in upper and "FOR UPDATE" in upper:
                return _FakeResult(rows=[p_dup, p_primary])
            if "FROM RELATIONSHIPS" in upper:
                self._rel_calls += 1
                return _FakeResult(scalar=rel_primary if self._rel_calls == 1 else rel_dup)
            return _FakeResult(rows=[], scalar=None, rowcount=0)

        def add(self, obj: Any) -> None:
            pass

        async def flush(self) -> None:
            pass

        async def commit(self) -> None:
            pass

    monkeypatch.setattr(batch_service.ledger_service, "recalc_totals", AsyncMock())
    fake_session = _FakeSession()

    result = asyncio.run(batch_service.merge_persons(fake_session, 20, 10))  # type: ignore[arg-type]
    assert captured_sql, "应执行 SQL 查询"
    lock_sql = captured_sql[0].upper()
    assert "FOR UPDATE" in lock_sql
    assert "ORDER BY PERSONS.ID ASC" in lock_sql
    assert len(result["persona_tags"]) == 12
    assert len(result["dropped_persona_tags"]) == 3
    assert result["note_truncated"] is True
    assert result["circle"] == "core"


def test_slo_pg_health_savepoints_isolate_partial_permission_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1: pg_stat_activity / pg_stat_statements 报错时须各自回滚 savepoint，不拖垮其他统计。"""
    nested_count = 0

    class _FakeMappingResult:
        def __init__(self, rows: list[dict[str, Any]] | None = None, first_row: Any = None):
            self._rows = rows or []
            self._first = first_row

        def mappings(self) -> _FakeMappingResult:
            return self

        def all(self) -> list[dict[str, Any]]:
            return self._rows

        def first(self) -> Any:
            return self._first

        def scalar_one(self) -> Any:
            return False

    class _FakeRawSession:
        @asynccontextmanager
        async def begin_nested(self):
            nonlocal nested_count
            nested_count += 1
            yield

        async def execute(self, stmt: Any) -> _FakeMappingResult:
            sql = str(stmt)
            if "pg_stat_database" in sql:
                return _FakeMappingResult(first_row=(99.5,))
            if "pg_stat_user_tables" in sql:
                return _FakeMappingResult(
                    rows=[
                        {
                            "relname": "persons",
                            "live_tuples": 100,
                            "dead_tuples": 5,
                            "seq_scan": 10,
                            "idx_scan": 90,
                        }
                    ]
                )
            if "pg_stat_activity" in sql:
                raise PermissionError("permission denied for view pg_stat_activity")
            if "pg_extension" in sql:
                raise PermissionError("permission denied for pg_extension")
            return _FakeMappingResult(rows=[])

    @asynccontextmanager
    async def _fake_session_local():
        yield _FakeRawSession()

    monkeypatch.setattr(slo_service, "SessionLocal", _fake_session_local)
    health = asyncio.run(slo_service._collect_pg_health())
    assert nested_count >= 5, "每个可选 pg_stat_* 查询都必须在独立 begin_nested() 子事务中执行"
    assert health["available"] is True
    assert health["cache_hit_ratio"] == 99.5
    assert len(health["tables"]) == 1
    assert health["slow_queries"]["active_slow_count"] == 0


def test_main_middleware_wires_record_api_sample() -> None:
    """P1: main.py 中间件必须调用 slo_service.record_api_sample。"""
    main_src = (Path(__file__).resolve().parents[2] / "app" / "main.py").read_text(encoding="utf-8")
    assert "slo_service.record_api_sample(" in main_src
    slo_service.clear_api_samples()
    slo_service.record_api_sample(200, 42, recorded_at=datetime.now(UTC))
    slo = slo_service._compute_api_slo(24)
    assert slo["sample_count"] == 1
    assert slo["p50_ms"] == 42
    assert slo["status"] == "healthy"
    slo_service.clear_api_samples()
