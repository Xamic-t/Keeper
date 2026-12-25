"""Keeper v1.1.8 核心服务单测：批量打标换圈、无损去重合并、ClawBot 推送与勿扰静默、SLO 健康。"""

from __future__ import annotations

import shutil
import tempfile
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.core.clock import BUSINESS_TZ
from app.core.errors import AppError, ErrorCode
from app.models.agent_run import AgentRun
from app.models.event import Event, Reminder
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.job import BackgroundJob
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.notification import NotificationChannel
from app.models.perception import PerceptionState
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.preference import InferredPreference
from app.models.relationship import Relationship
from app.models.temperature import TemperatureSnapshot
from app.models.todo import Todo
from app.models.todo_template import TodoTemplate
from app.models.vector import VectorChunk
from app.services import notify as notify_service
from app.services import person as person_service
from app.services import person_batch as batch_service
from app.services import slo as slo_service
from tests.conftest import Account, rls_session


async def test_batch_update_persons_tags_circle_and_rls(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users

    async with rls_session(user_a.id) as session_a:
        p1 = await person_service.create_person(
            session_a,
            user_a.id,
            nickname="王姐",
            roles=["customer"],
            persona_tags=["老客户"],
            circle="pool",
        )
        p2 = await person_service.create_person(
            session_a,
            user_a.id,
            nickname="李总",
            roles=["customer"],
            persona_tags=["企业老板", "旧标签"],
            circle="pool",
        )
        p1_id = int(p1.person.id or 0)
        p2_id = int(p2.person.id or 0)

    async with rls_session(user_b.id) as session_b:
        pb = await person_service.create_person(
            session_b,
            user_b.id,
            nickname="对手客户",
            roles=["customer"],
            persona_tags=["原标签"],
            circle="pool",
        )
        pb_id = int(pb.person.id or 0)

    # 批量增删标签 + 升入核心圈，并混入 user_b 的 person_id 验证 RLS 自动跳过
    async with rls_session(user_a.id) as session_a:
        res = await batch_service.batch_update_persons(
            session_a,
            [p1_id, p2_id, pb_id],
            add_persona_tags=["高潜客户", "老客户"],
            remove_persona_tags=["旧标签"],
            circle="core",
        )
        assert res["updated_count"] == 2
        assert set(res["updated_ids"]) == {p1_id, p2_id}
        assert res["skipped_ids"] == [pb_id]

        d1 = await person_service.get_person_detail(session_a, p1_id)
        d2 = await person_service.get_person_detail(session_a, p2_id)
        assert d1.person.persona_tags == ["老客户", "高潜客户"]
        assert d1.relationship.circle == "core"
        assert d2.person.persona_tags == ["企业老板", "高潜客户", "老客户"]
        assert d2.relationship.circle == "core"

        with pytest.raises(AppError) as exc_info:
            await batch_service.batch_update_persons(session_a, [p1_id])
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    # 确认 user_b 数据完全未受影响
    async with rls_session(user_b.id) as session_b:
        db = await person_service.get_person_detail(session_b, pb_id)
        assert db.person.persona_tags == ["原标签"]
        assert db.relationship.circle == "pool"


async def test_find_duplicates_and_lossless_merge_all_tables(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    today = date.today()

    async with rls_session(user_a.id) as session:
        p_main = Person(
            user_id=user_a.id,
            nickname="张老板",
            aliases=["老张"],
            platform_ids={"wechat": "wx_zhang_001"},
            contact={"phone": "13800138000"},
            persona_tags=["企业老板"],
            note="主档案备注",
            status="confirmed",
        )
        p_dup = Person(
            user_id=user_a.id,
            nickname="张老板（上海）",
            aliases=["张总"],
            platform_ids={"wechat": "wx_zhang_001", "douyin": "dy_8899"},
            contact={"email": "zhang@example.com"},
            persona_tags=["投资人"],
            note="重复档案补充备注",
            status="confirmed",
        )
        session.add_all([p_main, p_dup])
        await session.flush()
        main_id = int(p_main.id or 0)
        dup_id = int(p_dup.id or 0)

        session.add(
            Relationship(
                user_id=user_a.id,
                person_id=main_id,
                roles=["customer"],
                circle="pool",
                stage="new",
                taboo=["海鲜"],
                last_interaction_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        session.add(
            Relationship(
                user_id=user_a.id,
                person_id=dup_id,
                roles=["dealer"],
                circle="core",
                stage="familiar",
                birthday_type="solar",
                birthday_solar=date(1985, 6, 15),
                gift_budget_min=Decimal("500.00"),
                gift_budget_max=Decimal("1500.00"),
                taboo=["海鲜", "白酒"],
                last_interaction_at=datetime(2026, 2, 10, tzinfo=UTC),
            )
        )

        # 造冲突唯一约束记录 + 普通多表记录
        raw = RawInput(
            user_id=user_a.id,
            person_id=dup_id,
            kind="text",
            raw_text="张总爱喝岩茶",
            status="done",
        )
        session.add(raw)
        await session.flush()

        session.add(
            ChatSegment(
                user_id=user_a.id,
                raw_input_id=int(raw.id or 0),
                person_id=dup_id,
                speaker="other",
                content="喜欢武夷岩茶",
                seq=1,
            )
        )
        session.add(
            Fact(
                user_id=user_a.id,
                person_id=dup_id,
                content="喜欢武夷岩茶",
                category="preference",
                confidence=0.9,
                source_type="text",
                source_id=raw.id,
                status="confirmed",
            )
        )
        ev = Event(
            user_id=user_a.id,
            person_id=dup_id,
            type="custom",
            title="拜访茶室",
            occurs_on=today,
            status="confirmed",
        )
        session.add(ev)
        await session.flush()
        session.add(
            Reminder(
                user_id=user_a.id,
                event_id=int(ev.id or 0),
                person_id=dup_id,
                remind_on=today,
                level="d0",
                status="pending",
            )
        )
        session.add(
            Todo(
                user_id=user_a.id,
                person_id=dup_id,
                title="寄岩茶样品",
                source="manual",
                status="open",
            )
        )
        session.add(
            TodoTemplate(
                user_id=user_a.id,
                person_id=dup_id,
                title="季度问候",
                rrule="FREQ=MONTHLY",
            )
        )
        session.add_all(
            [
                Ledger(
                    user_id=user_a.id,
                    person_id=main_id,
                    direction="in",
                    kind="order",
                    amount=Decimal("1000.00"),
                    occurred_at=today,
                    status="confirmed",
                ),
                Ledger(
                    user_id=user_a.id,
                    person_id=dup_id,
                    direction="in",
                    kind="order",
                    amount=Decimal("2500.00"),
                    occurred_at=today,
                    status="confirmed",
                ),
            ]
        )
        session.add_all(
            [
                Tag(user_id=user_a.id, person_id=main_id, key="preference", value="喝茶"),
                Tag(user_id=user_a.id, person_id=dup_id, key="preference", value="喝茶"),
                Tag(user_id=user_a.id, person_id=dup_id, key="industry", value="贸易"),
            ]
        )
        session.add_all(
            [
                PersonTag(
                    user_id=user_a.id,
                    person_id=main_id,
                    label="大客户",
                    category="wealth",
                    is_pinned=False,
                ),
                PersonTag(
                    user_id=user_a.id,
                    person_id=dup_id,
                    label="大客户",
                    category="wealth",
                    is_pinned=True,
                ),
                PersonTag(
                    user_id=user_a.id,
                    person_id=dup_id,
                    label="茶友",
                    category="custom",
                    is_pinned=False,
                ),
            ]
        )
        session.add_all(
            [
                InferredPreference(
                    user_id=user_a.id,
                    person_id=main_id,
                    kind="gift",
                    label="岩茶礼盒",
                    reason="主档偏好",
                    confidence=0.8,
                ),
                InferredPreference(
                    user_id=user_a.id,
                    person_id=dup_id,
                    kind="gift",
                    label="岩茶礼盒",
                    reason="重复偏好",
                    confidence=0.7,
                ),
                InferredPreference(
                    user_id=user_a.id,
                    person_id=dup_id,
                    kind="gift",
                    label="紫砂壶",
                    reason="新增偏好",
                    confidence=0.75,
                ),
            ]
        )
        session.add_all(
            [
                PerceptionState(
                    user_id=user_a.id,
                    person_id=main_id,
                    state="cooldown",
                    ignore_streak=2,
                ),
                PerceptionState(
                    user_id=user_a.id,
                    person_id=dup_id,
                    state="active",
                    reason_code="need_detected",
                    ignore_streak=0,
                ),
            ]
        )
        session.add_all(
            [
                TemperatureSnapshot(
                    user_id=user_a.id, person_id=main_id, day=today, score=70
                ),
                TemperatureSnapshot(
                    user_id=user_a.id, person_id=dup_id, day=today, score=80
                ),
                TemperatureSnapshot(
                    user_id=user_a.id,
                    person_id=dup_id,
                    day=today - timedelta(days=1),
                    score=76,
                ),
            ]
        )
        session.add(
            VectorChunk(
                user_id=user_a.id,
                person_id=dup_id,
                scope="memory",
                content="张老板喜欢岩茶",
                source_type="fact",
            )
        )
        await session.commit()

        # 1) 查重命中
        candidates = await batch_service.find_duplicate_persons(session)
        assert len(candidates) == 1
        assert "shared_platform_id" in candidates[0]["reasons"]

        # 2) 无损合并
        merged = await batch_service.merge_persons(session, main_id, dup_id)
        assert merged["primary_id"] == main_id
        assert merged["merged_from_id"] == dup_id
        assert merged["circle"] == "core"
        assert "张老板（上海）" in merged["aliases"]
        assert "张总" in merged["aliases"]
        assert set(["企业老板", "投资人", "大客户", "茶友"]).issubset(
            set(merged["persona_tags"])
        )
        assert merged["moved"]["facts"] == 1
        assert merged["moved"]["events"] == 1
        assert merged["moved"]["reminders"] == 1
        assert merged["moved"]["todos"] == 1
        assert merged["moved"]["todo_templates"] == 1
        assert merged["moved"]["ledger"] == 1
        assert merged["moved"]["tags"] == 1  # 重复的喝茶已去重
        assert merged["moved"]["person_tags"] == 1  # 大客户去重并保留置顶
        assert merged["moved"]["preferences"] == 1  # 岩茶礼盒去重，紫砂壶迁入
        assert merged["moved"]["perception_states"] == 1
        assert merged["moved"]["temperature_snapshots"] == 1
        assert merged["moved"]["vector_chunks"] == 1

        # 3) 校验库内最终状态
        assert await session.get(Person, dup_id) is None
        main_after = await session.get(Person, main_id)
        assert main_after is not None
        assert main_after.summary_stale is True
        assert main_after.platform_ids["douyin"] == "dy_8899"
        assert main_after.contact["email"] == "zhang@example.com"
        assert "重复档案补充备注" in (main_after.note or "")

        rel_after = (
            await session.execute(
                select(Relationship).where(Relationship.person_id == main_id)
            )
        ).scalar_one()
        assert rel_after.circle == "core"
        assert rel_after.stage == "familiar"
        assert rel_after.birthday_solar == date(1985, 6, 15)
        assert set(rel_after.taboo) == {"海鲜", "白酒"}
        assert rel_after.total_in == Decimal("3500.00")

        ps_after = (
            await session.execute(
                select(PerceptionState).where(PerceptionState.person_id == main_id)
            )
        ).scalar_one()
        assert ps_after.state == "active"
        assert ps_after.ignore_streak == 0

        pinned_tag = (
            await session.execute(
                select(PersonTag).where(
                    PersonTag.person_id == main_id, PersonTag.label == "大客户"
                )
            )
        ).scalar_one()
        assert pinned_tag.is_pinned is True

    # 4) 跨用户 RLS：user_b 不可见也不可合并 user_a 的档案
    async with rls_session(user_b.id) as session_b:
        assert await batch_service.find_duplicate_persons(session_b) == []
        with pytest.raises(AppError) as exc_info:
            await batch_service.merge_persons(session_b, main_id, dup_id)
        assert exc_info.value.code == ErrorCode.NOT_FOUND


async def test_notify_clawbot_adapter_and_ssrf_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            pass

        async def post(
            self, url: str, *, json: dict[str, Any], headers: dict[str, str] | None = None
        ) -> httpx.Response:
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers or {}
            return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})

    monkeypatch.setattr(
        "app.services.settings.assert_safe_resolved_ips",
        lambda host, port=443: ["1.2.3.4"],
    )
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    channel = NotificationChannel(
        id=9,
        user_id=1,
        kind="clawbot",
        name="腾讯 ClawBot",
        config={
            "webhook": "https://api.clawbot.qq.com/v1/webhook/send",
            "token": "secret-claw-token",
            "chat_id": "room-1",
        },
        priority=1,
        is_active=True,
    )
    msg = notify_service.Outgoing(title="测试", markdown="内容", text="内容")
    assert await notify_service.send_via(channel, msg) is True
    assert captured["url"] == "https://api.clawbot.qq.com/v1/webhook/send"
    assert captured["headers"]["Authorization"] == "Bearer secret-claw-token"
    assert captured["json"]["chat_id"] == "room-1"

    # SSRF 防护：内网 / 非白名单地址直接拦截
    with pytest.raises(AppError) as exc_info:
        notify_service.validate_clawbot_url("https://127.0.0.1/hook")
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    bad_channel = NotificationChannel(
        id=10,
        user_id=1,
        kind="clawbot",
        name="恶意地址",
        config={"webhook": "https://evil.example.com/hook"},
        priority=1,
        is_active=True,
    )
    assert await notify_service.send_via(bad_channel, msg) is False


async def test_notify_dnd_quiet_hours_and_urgent_override(
    monkeypatch: pytest.MonkeyPatch,
    single_user: Account,
) -> None:
    tmp_dir = tempfile.mkdtemp(prefix="keeper_dnd_ops_")
    monkeypatch.setattr(notify_service, "_DND_QUEUE_FILE", Path(tmp_dir) / "dnd.json")
    try:
        notify_service.clear_deferred_pushes()
        sent_titles: list[str] = []

        fake_channel = NotificationChannel(
            id=11,
            user_id=single_user.id,
            kind="clawbot",
            name="ClawBot",
            config={"token": "tok", "dnd_start": "22:00", "dnd_end": "08:00"},
            priority=1,
            is_active=True,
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

        # 校验 BUSINESS_TZ 跨夜窗口（23:30 属于 22:00-08:00；09:00 不属于）
        night_local = datetime(2026, 12, 25, 23, 30, tzinfo=BUSINESS_TZ)
        morning_local = datetime(2026, 12, 26, 9, 0, tzinfo=BUSINESS_TZ)
        # 对应 UTC 15:30 = 上海 23:30
        night_utc = datetime(2026, 12, 25, 15, 30, tzinfo=UTC)

        assert notify_service.is_in_dnd_window("22:00", "08:00", now=night_local) is True
        assert notify_service.is_in_dnd_window("22:00", "08:00", now=night_utc) is True
        assert notify_service.is_in_dnd_window("22:00", "08:00", now=morning_local) is False
        noon_local = datetime(2026, 12, 25, 13, 0, tzinfo=BUSINESS_TZ)
        assert notify_service.is_in_dnd_window("12:00", "14:00", now=noon_local) is True

        normal_msg = notify_service.Outgoing(title="普通日提醒", markdown="m", text="t")
        urgent_msg = notify_service.Outgoing(title="紧急告警", markdown="m", text="t", urgent=True)

        async with rls_session(single_user.id) as session:
            # 1) 夜间非紧急推送被静默入队，不外发
            res_night = await notify_service.push(
                session, single_user.id, normal_msg, now=night_local
            )
            assert res_night is None
            assert sent_titles == []
            assert notify_service.peek_deferred_count(single_user.id) == 1

            # 2) 夜间紧急推送不受 DND 抑制，立即送达
            res_urgent = await notify_service.push(
                session, single_user.id, urgent_msg, now=night_local
            )
            assert res_urgent == "ClawBot"
            assert sent_titles == ["紧急告警"]

            # 3) 仍在夜间 flush 不会发出
            night_flushed = await notify_service.flush_deferred(
                session, single_user.id, now=night_local
            )
            assert night_flushed == 0
            assert notify_service.peek_deferred_count(single_user.id) == 1

            # 4) 早上 09:00 离开静默窗后 flush 成功发出
            flushed = await notify_service.flush_deferred(
                session, single_user.id, now=morning_local
            )
            assert flushed == 1
            assert sent_titles == ["紧急告警", "普通日提醒"]
            assert notify_service.peek_deferred_count(single_user.id) == 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


async def test_slo_health_metrics_and_pg_fallback(
    monkeypatch: pytest.MonkeyPatch,
    single_user: Account,
) -> None:
    slo_service.clear_api_samples()
    for lat in (40, 80, 120, 200, 350):
        slo_service.record_api_sample(200, lat)
    slo_service.record_api_sample(500, 620)

    async with rls_session(single_user.id) as session:
        session.add_all(
            [
                AgentRun(
                    user_id=single_user.id,
                    run_id=f"slo-ok-{single_user.id}",
                    channel="native",
                    user_text="hi",
                    assistant_text="ok",
                    latency_ms=1200,
                    status="ok",
                ),
                AgentRun(
                    user_id=single_user.id,
                    run_id=f"slo-fail-{single_user.id}",
                    channel="native",
                    user_text="hi2",
                    assistant_text="",
                    latency_ms=4800,
                    status="failed",
                ),
            ]
        )
        session.add(
            ExtractionLog(
                user_id=single_user.id,
                model_name="deepseek-flash",
                prompt_version="v7",
                parsed_output={"facts": []},
                latency_ms=2100,
            )
        )
        session.add(
            BackgroundJob(
                user_id=single_user.id,
                kind="extract",
                payload={"raw_input_id": 1},
                status="pending",
            )
        )
        await session.commit()

        health = await slo_service.get_slo_health(session, window_hours=24)
        assert health["api"]["sample_count"] == 6
        assert health["api"]["error_count"] == 1
        assert health["api"]["p50_ms"] == 120
        assert health["api"]["p95_ms"] == 620
        assert health["llm"]["total_runs"] >= 2
        assert health["llm"]["failed_runs"] >= 1
        assert health["llm"]["extraction_count"] >= 1
        assert health["job_queue"]["pending"] >= 1
        assert health["postgres"]["available"] is True
        assert isinstance(health["postgres"]["tables"], list)

    # 模拟 PG 系统视图不可用时优雅降级
    async def _broken_pg() -> dict[str, Any]:
        return {
            "available": False,
            "cache_hit_ratio": None,
            "tables": [],
            "unused_indexes": [],
            "slow_queries": {"source": "unavailable", "active_slow_count": 0, "top_mean_ms": []},
            "warnings": ["pg_stat_unavailable:OperationalError"],
        }

    monkeypatch.setattr(slo_service, "_collect_pg_health", _broken_pg)
    async with rls_session(single_user.id) as session:
        degraded = await slo_service.get_slo_health(session, window_hours=6)
        assert degraded["postgres"]["available"] is False
        assert degraded["overall_status"] in ("degraded", "critical")
    slo_service.clear_api_samples()
