"""Batch M1：双圈层客户管理（核心圈 / 泛客池）、算力提醒隔离、升格提示与双账号 RLS 验证。"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.models.event import Event
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.temperature import TemperatureSnapshot
from app.services import circle_promotion as promo_service
from app.services import confirm as confirm_service
from app.services import extract as extract_service
from app.services import person as person_service
from app.services import reminder as reminder_service
from app.services import temperature as temp_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


async def test_dual_circle_counts_filtering_and_cross_circle_search(
    single_user: Account,
) -> None:
    """核心圈/泛客池分页过滤与计数准确，关键词搜索默认跨两层全局检索。"""
    async with rls_session(single_user.id) as session:
        core_p = await person_service.create_person(
            session, single_user.id, nickname="大客王总", roles=["customer"], circle="core"
        )
        pool_p = await person_service.create_person(
            session, single_user.id, nickname="散客王小明", roles=["customer"], circle="pool"
        )
        # pending 人不计入圈层人数
        await person_service.create_person(
            session,
            single_user.id,
            nickname="待确认王五",
            roles=["customer"],
            status="pending",
            circle="pool",
        )

        core_count, pool_count = await person_service.count_circles(session)
        assert (core_count, pool_count) == (1, 1)

        core_items, core_total = await person_service.list_persons(
            session, offset=0, limit=20, circle="core"
        )
        pool_items, pool_total = await person_service.list_persons(
            session, offset=0, limit=20, circle="pool"
        )
        assert core_total == 1 and [i.person.id for i in core_items] == [core_p.person.id]
        assert pool_total == 1 and [i.person.id for i in pool_items] == [pool_p.person.id]

        # 带 keyword 时自动跨两层全局搜索
        search_items, search_total = await person_service.list_persons(
            session, offset=0, limit=20, keyword="王", circle="core"
        )
        assert search_total == 2
        assert {i.relationship.circle for i in search_items} == {"core", "pool"}


async def test_300_persons_compute_and_reminder_isolation(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRD §7 验收：30 核心 + 270 泛客；温度只算核心圈 30 人；泛客结款到期不漏提醒，生日不打扰。"""
    today = date(2026, 12, 13)
    due_day = today + timedelta(days=3)

    async with rls_session(single_user.id) as session:
        core_persons = [
            Person(user_id=single_user.id, nickname=f"核心客{i}", status="confirmed")
            for i in range(30)
        ]
        pool_persons = [
            Person(user_id=single_user.id, nickname=f"泛客{i}", status="confirmed")
            for i in range(270)
        ]
        session.add_all(core_persons + pool_persons)
        await session.flush()

        rels = [
            Relationship(user_id=single_user.id, person_id=p.id, roles=["customer"], circle="core")
            for p in core_persons
        ] + [
            Relationship(user_id=single_user.id, person_id=p.id, roles=["customer"], circle="pool")
            for p in pool_persons
        ]
        session.add_all(rels)

        # 核心客生日（触发）、泛客生日（跳过）、泛客结款到期与手动事件（放行）
        core_p0 = core_persons[0]
        pool_p0 = pool_persons[0]
        assert core_p0.id is not None and pool_p0.id is not None
        session.add_all(
            [
                Event(
                    user_id=single_user.id,
                    person_id=core_p0.id,
                    type="birthday",
                    title="核心客0生日",
                    occurs_on=due_day,
                    status="confirmed",
                ),
                Event(
                    user_id=single_user.id,
                    person_id=pool_p0.id,
                    type="birthday",
                    title="泛客0生日",
                    occurs_on=due_day,
                    status="confirmed",
                ),
                Event(
                    user_id=single_user.id,
                    person_id=pool_p0.id,
                    type="payment_due",
                    title="泛客0结款到期",
                    occurs_on=due_day,
                    status="confirmed",
                ),
                Event(
                    user_id=single_user.id,
                    person_id=pool_p0.id,
                    type="custom",
                    title="泛客0取货约定",
                    occurs_on=due_day,
                    status="confirmed",
                ),
            ]
        )
        await session.commit()

    async def _fake_extract(**kwargs: object) -> ModelReply:
        return ModelReply(
            parsed={
                "headline": "提醒标题",
                "suggestion": "跟进一下",
                "reasons": ["日历到期"],
                "script": "你好",
            },
            raw="{}",
            provider="test",
            model="test",
        )

    monkeypatch.setattr(vision, "extract", _fake_extract)

    async with rls_session(single_user.id) as session:
        computed = await temp_service.snapshot_all(session, single_user.id, today=today)
        assert computed == 30

        snap_count = (
            await session.execute(select(func.count(TemperatureSnapshot.id)))
        ).scalar_one()
        assert snap_count == 30

        # 读泛客温度不写新快照
        pool_temp = await temp_service.read(session, pool_p0.id, today=today)
        assert pool_temp["score"] is None and pool_temp["insufficient"] is True
        snap_count_after = (
            await session.execute(select(func.count(TemperatureSnapshot.id)))
        ).scalar_one()
        assert snap_count_after == 30

        # 扫描到期事件：核心生日 + 泛客结款 + 泛客自定义 = 3 条；泛客生日被拦截
        drafts = await reminder_service.scan_due_events(session, today)
        draft_pairs = {(d.person_id, (await session.get(Event, d.event_id)).type) for d in drafts}
        assert draft_pairs == {
            (core_p0.id, "birthday"),
            (pool_p0.id, "payment_due"),
            (pool_p0.id, "custom"),
        }


async def test_promotion_signals_cooldown_and_override(single_user: Account) -> None:
    """三大升格信号 + 30 天冷却 + 出现更高额单笔收款破冷却。"""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

    async with rls_session(single_user.id) as session:
        p_big = await person_service.create_person(
            session, single_user.id, nickname="大额泛客", roles=["customer"], circle="pool"
        )
        p_freq = await person_service.create_person(
            session, single_user.id, nickname="高频泛客", roles=["customer"], circle="pool"
        )
        p_same_hour = await person_service.create_person(
            session, single_user.id, nickname="连发碎话客", roles=["customer"], circle="pool"
        )
        p_intent = await person_service.create_person(
            session, single_user.id, nickname="团购意向客", roles=["customer"], circle="pool"
        )
        p_core = await person_service.create_person(
            session, single_user.id, nickname="已是核心客", roles=["customer"], circle="core"
        )

        # 1) 大额收款 ¥1200（核心客也给一笔确认不会进入泛客候选）
        session.add_all(
            [
                Ledger(
                    user_id=single_user.id,
                    person_id=p_big.person.id,
                    direction="in",
                    kind="order",
                    amount=Decimal("1200.00"),
                    occurred_at=now.date() - timedelta(days=2),
                    status="confirmed",
                ),
                Ledger(
                    user_id=single_user.id,
                    person_id=p_core.person.id,
                    direction="in",
                    kind="order",
                    amount=Decimal("5000.00"),
                    occurred_at=now.date() - timedelta(days=1),
                    status="confirmed",
                ),
            ]
        )

        # 2) 高频：近 14 天 3 次独立 6h 会话 vs 1 小时内连发 3 条（只算 1 次）
        for offset_days in (1, 3, 5):
            raw = RawInput(
                user_id=single_user.id,
                person_id=p_freq.person.id,
                kind="text",
                status="done",
                created_at=now - timedelta(days=offset_days),
            )
            session.add(raw)
        for offset_mins in (10, 20, 30):
            raw = RawInput(
                user_id=single_user.id,
                person_id=p_same_hour.person.id,
                kind="text",
                status="done",
                created_at=now - timedelta(minutes=offset_mins),
            )
            session.add(raw)
            await session.flush()
            session.add(
                ChatSegment(
                    user_id=single_user.id,
                    raw_input_id=raw.id,
                    person_id=p_same_hour.person.id,
                    speaker="other",
                    content="在吗",
                    said_at=now - timedelta(minutes=offset_mins),
                    seq=0,
                )
            )

        # 3) 大单意向事实
        session.add(
            Fact(
                user_id=single_user.id,
                person_id=p_intent.person.id,
                content="咨询 30 人公司团建茶歇",
                category="situation",
                confidence=0.9,
                source_type="text",
                status="confirmed",
            )
        )
        await session.commit()

        candidates = await promo_service.list_promotion_candidates(session, now=now)
        cand_ids = {c.person_id for c in candidates}
        assert cand_ids == {p_big.person.id, p_freq.person.id, p_intent.person.id}
        assert p_same_hour.person.id not in cand_ids
        assert p_core.person.id not in cand_ids

        # 点「暂不关注」→ 30 天内不再提示
        assert p_big.person.id is not None
        await promo_service.dismiss_promotion(session, p_big.person.id, now=now)
        after_dismiss = await promo_service.list_promotion_candidates(
            session, now=now + timedelta(days=10)
        )
        assert p_big.person.id not in {c.person_id for c in after_dismiss}

        # 冷却期内再收一笔更高额 ¥1500 → 立即重新提示
        session.add(
            Ledger(
                user_id=single_user.id,
                person_id=p_big.person.id,
                direction="in",
                kind="order",
                amount=Decimal("1500.00"),
                occurred_at=(now + timedelta(days=11)).date(),
                status="confirmed",
            )
        )
        await session.commit()
        after_higher = await promo_service.list_promotion_candidates(
            session, now=now + timedelta(days=12)
        )
        assert p_big.person.id in {c.person_id for c in after_higher}


async def test_confirmations_circle_priority_and_pending_person_circle_choice(
    single_user: Account,
) -> None:
    """确认队列核心圈排泛客池前；AI 新人默认落 pool，确认时可一键改选 core。"""
    async with rls_session(single_user.id) as session:
        core_p = await person_service.create_person(
            session, single_user.id, nickname="核心王姐", roles=["customer"], circle="core"
        )
        pool_p = await person_service.create_person(
            session, single_user.id, nickname="泛客小李", roles=["customer"], circle="pool"
        )
        t_old = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        t_new = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
        session.add_all(
            [
                Fact(
                    user_id=single_user.id,
                    person_id=core_p.person.id,
                    content="喜欢白茶",
                    category="preference",
                    confidence=0.9,
                    source_type="text",
                    status="pending",
                    created_at=t_old,
                ),
                Fact(
                    user_id=single_user.id,
                    person_id=pool_p.person.id,
                    content="喜欢美式",
                    category="preference",
                    confidence=0.9,
                    source_type="text",
                    status="pending",
                    created_at=t_new,
                ),
            ]
        )
        await session.commit()

        groups = await confirm_service.list_confirmations(session)
        # 即使泛客时间更新，核心圈仍排在泛客池前
        assert [g.person_id for g in groups] == [core_p.person.id, pool_p.person.id]
        assert [g.person_circle for g in groups] == ["core", "pool"]

        pool_only = await confirm_service.list_confirmations(session, circle="pool")
        assert [g.person_id for g in pool_only] == [pool_p.person.id]

        # 回滚兼容路径：传 auto_confirm=False 建 pending 人默认落 pool，确认时可一键改选 core
        pending_id = await extract_service._resolve_or_create_person(
            session,
            single_user.id,
            extract_service.ExtractionResult(detected_name="陌生大客"),
            auto_confirm=False,
        )
        assert pending_id is not None
        rel_before = (
            await session.execute(select(Relationship).where(Relationship.person_id == pending_id))
        ).scalar_one()
        assert rel_before.circle == "pool"

        await confirm_service.confirm_person(session, pending_id, circle="core")
        await session.refresh(rel_before)
        assert rel_before.circle == "core"


async def test_circle_endpoints_and_two_account_rls(two_users: tuple[Account, Account]) -> None:
    """HTTP 接口契约与双账号 RLS 交叉隔离验收。"""
    user_a, user_b = two_users
    async with new_client() as ca, new_client() as cb:
        csrf_a = await login(ca, user_a)
        csrf_b = await login(cb, user_b)

        created = await ca.post(
            "/api/persons",
            json={"nickname": "烘焙泛客", "circle": "pool"},
            headers=csrf_headers(csrf_a),
        )
        assert created.status_code == 201
        pid = created.json()["data"]["id"]
        assert created.json()["data"]["relationship"]["circle"] == "pool"

        listed = await ca.get("/api/persons", params={"circle": "pool"})
        assert listed.status_code == 200
        assert listed.json()["meta"]["core_count"] == 0
        assert listed.json()["meta"]["pool_count"] == 1

        # 账号 B 越权改圈层 / 忽略升格提示必须 404
        rls_patch = await cb.patch(
            f"/api/persons/{pid}/circle",
            json={"circle": "core"},
            headers=csrf_headers(csrf_b),
        )
        assert rls_patch.status_code == 404
        rls_dismiss = await cb.post(
            f"/api/persons/{pid}/promotion-dismiss",
            headers=csrf_headers(csrf_b),
        )
        assert rls_dismiss.status_code == 404

        # 账号 A 正常移入核心圈
        moved = await ca.patch(
            f"/api/persons/{pid}/circle",
            json={"circle": "core"},
            headers=csrf_headers(csrf_a),
        )
        assert moved.status_code == 200
        assert moved.json()["data"]["circle"] == "core"
