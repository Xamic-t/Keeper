"""v1.1.7 回收站软删除、严格隔离示例工作区与月度简报服务层单测（脱离 HTTP，真 Postgres + RLS）。"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.errors import AppError, ErrorCode
from app.models.event import Event, Reminder
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.product import Product
from app.models.todo import Todo
from app.services import trash_sample as svc
from tests.conftest import Account, rls_session


async def _seed_real_records(user: Account, *, month_date: date | None = None) -> dict[str, int]:
    """为指定账号创建 6 张核心表的真实业务记录（is_sample=False）。"""
    ref_day = month_date or date(2026, 12, 15)
    ref_dt = datetime(ref_day.year, ref_day.month, ref_day.day, 10, 0, tzinfo=UTC)
    async with rls_session(user.id) as session:
        person = Person(
            user_id=user.id,
            nickname="真实客户王总",
            status="confirmed",
            is_sample=False,
            created_at=ref_dt,
        )
        session.add(person)
        await session.flush()
        assert person.id is not None

        fact = Fact(
            user_id=user.id,
            person_id=person.id,
            content="偏好武夷岩茶，周末不接工作电话",
            category="preference",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            is_sample=False,
            created_at=ref_dt,
        )
        event = Event(
            user_id=user.id,
            person_id=person.id,
            type="custom",
            title="年度拜访",
            occurs_on=ref_day,
            source_type="manual",
            status="confirmed",
            is_sample=False,
            created_at=ref_dt,
        )
        todo = Todo(
            user_id=user.id,
            person_id=person.id,
            title="寄送茶叶试喝装",
            source="manual",
            due_date=ref_day,
            status="done",
            done_at=ref_dt,
            is_sample=False,
            created_at=ref_dt,
        )
        product = Product(
            user_id=user.id,
            name="大红袍品鉴盒",
            category="茶礼",
            price_min=Decimal("480.00"),
            price_max=Decimal("680.00"),
            status="active",
            is_sample=False,
            created_at=ref_dt,
        )
        ledger = Ledger(
            user_id=user.id,
            person_id=person.id,
            direction="in",
            kind="order",
            amount=Decimal("1280.00"),
            occurred_at=ref_day,
            source_type="manual",
            status="confirmed",
            is_sample=False,
            created_at=ref_dt,
        )
        session.add_all([fact, event, todo, product, ledger])
        await session.flush()
        assert (
            fact.id is not None
            and event.id is not None
            and todo.id is not None
            and product.id is not None
            and ledger.id is not None
        )

        reminder = Reminder(
            user_id=user.id,
            event_id=event.id,
            person_id=person.id,
            remind_on=ref_day,
            level="d0",
            status="clicked",
            sent_at=ref_dt,
            created_at=ref_dt,
        )
        session.add(reminder)
        await session.commit()

        return {
            "person": person.id,
            "fact": fact.id,
            "event": event.id,
            "todo": todo.id,
            "product": product.id,
            "ledger": ledger.id,
        }


async def test_soft_delete_list_and_restore_all_six_entities(single_user: Account) -> None:
    ids = await _seed_real_records(single_user)

    async with rls_session(single_user.id) as session:
        # 逐类软删除
        for etype, eid in ids.items():
            item = await svc.soft_delete_entity(session, etype, eid)
            assert item.entity_type == etype
            assert item.entity_id == eid
            assert item.days_remaining == svc.TRASH_RETENTION_DAYS
            assert item.is_sample is False

            # 幂等再次软删除不报错
            again = await svc.soft_delete_entity(session, etype, eid)
            assert again.deleted_at == item.deleted_at

        trash_all = await svc.list_trash(session)
        assert len(trash_all) == 6

        trash_products = await svc.list_trash(session, entity_type="product")
        assert len(trash_products) == 1
        assert trash_products[0].entity_id == ids["product"]
        assert trash_products[0].title == "大红袍品鉴盒"

        # 逐类恢复
        for etype, eid in ids.items():
            restored = await svc.restore_trash_item(session, etype, eid)
            assert restored.entity_type == etype
            assert restored.entity_id == eid

        assert await svc.list_trash(session) == []

        # 恢复不在回收站中的记录应报 INVALID_STATE
        with pytest.raises(AppError) as exc_info:
            await svc.restore_trash_item(session, "person", ids["person"])
        assert exc_info.value.code == ErrorCode.INVALID_STATE

        # 非法类型报 VALIDATION_ERROR
        with pytest.raises(AppError) as bad_exc:
            await svc.soft_delete_entity(session, "unknown_type", 1)
        assert bad_exc.value.code == ErrorCode.VALIDATION_ERROR


async def test_purge_expired_trash_only_removes_items_older_than_30_days(
    single_user: Account,
) -> None:
    ids = await _seed_real_records(single_user)
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

    async with rls_session(single_user.id) as session:
        # todo 设为 31 天前删除（已过期），product 设为 10 天前删除（仍在保留期内），person 未删除
        todo = await session.get(Todo, ids["todo"])
        product = await session.get(Product, ids["product"])
        assert todo is not None and product is not None
        todo.deleted_at = now - timedelta(days=31)
        product.deleted_at = now - timedelta(days=10)
        session.add_all([todo, product])
        await session.commit()

        purged = await svc.purge_expired_trash(session, days=30, now=now)
        assert purged["todos"] == 1
        assert purged["products"] == 0
        assert purged["persons"] == 0
        assert purged["total"] == 1

        assert await session.get(Todo, ids["todo"]) is None
        still_in_trash = await session.get(Product, ids["product"])
        assert still_in_trash is not None and still_in_trash.deleted_at is not None
        active_person = await session.get(Person, ids["person"])
        assert active_person is not None and active_person.deleted_at is None


async def test_sample_workspace_strict_isolation_never_touches_real_data(
    single_user: Account,
) -> None:
    real_ids = await _seed_real_records(single_user)

    async with rls_session(single_user.id) as session:
        # 1. 首次加载示例工作区：严格 3 位联系人 + 5 件产品 + 示例事实/日程/待办/往来
        loaded = await svc.load_sample_workspace(session, single_user.id)
        assert loaded.already_loaded is False
        assert loaded.counts.persons == 3
        assert loaded.counts.products == 5
        assert loaded.counts.facts >= 4
        assert loaded.counts.events >= 2
        assert loaded.total == loaded.counts.total

        # 2. 再次加载保持幂等，不重复写入
        loaded_again = await svc.load_sample_workspace(session, single_user.id)
        assert loaded_again.already_loaded is True
        assert loaded_again.counts == loaded.counts

        # 3. 清空前预览只统计 is_sample=True，绝不含真实记录
        preview = await svc.preview_clear_sample(session)
        assert preview.has_sample is True
        assert preview.counts == loaded.counts
        assert preview.total == loaded.total

        # 4. 极端防护：即使误把一条真实事实（is_sample=False）挂在示例人名下，清理也绝不级联误删它
        sample_person = (
            await session.execute(select(Person).where(Person.is_sample.is_(True)).limit(1))
        ).scalar_one()
        assert sample_person.id is not None
        real_fact_on_sample = Fact(
            user_id=single_user.id,
            person_id=sample_person.id,
            content="用户手动记下的真实备注，绝不能被清示例误删",
            category="permanent",
            confidence=1.0,
            source_type="manual",
            status="confirmed",
            is_sample=False,
        )
        session.add(real_fact_on_sample)
        await session.commit()
        assert real_fact_on_sample.id is not None

        # 5. 清空示例工作区
        cleared = await svc.clear_sample_workspace(session)
        assert cleared.deleted.products == 5
        assert cleared.deleted.facts == loaded.counts.facts
        assert cleared.deleted.events == loaded.counts.events
        # 保护了挂载真实事实的那位示例人，其余 2 位示例人被清除
        assert cleared.deleted.persons == 2

        # 验证真实 6 类记录 + 挂在示例人下的真实事实全部 100% 完好无损
        assert await session.get(Person, real_ids["person"]) is not None
        assert await session.get(Fact, real_ids["fact"]) is not None
        assert await session.get(Event, real_ids["event"]) is not None
        assert await session.get(Todo, real_ids["todo"]) is not None
        assert await session.get(Product, real_ids["product"]) is not None
        assert await session.get(Ledger, real_ids["ledger"]) is not None
        assert await session.get(Fact, real_fact_on_sample.id) is not None

        # 删除这条特殊测试事实后再次清空，全部示例数据归零
        await session.delete(real_fact_on_sample)
        await session.commit()
        cleared_rest = await svc.clear_sample_workspace(session)
        assert cleared_rest.deleted.persons == 1
        preview_after = await svc.preview_clear_sample(session)
        assert preview_after.has_sample is False
        assert preview_after.total == 0


async def test_monthly_summary_counts_only_active_real_records_in_month(
    single_user: Account,
) -> None:
    real_ids = await _seed_real_records(single_user, month_date=date(2026, 11, 12))

    async with rls_session(single_user.id) as session:
        # 注入示例数据（不应计入月报）+ 另一月份的真实数据（不应计入 2026-11）
        await svc.load_sample_workspace(session, single_user.id)
        summary = await svc.get_monthly_summary(session, month="2026-11")
        assert summary.month == "2026-11"
        assert summary.persons_maintained == 1
        assert summary.facts_recorded == 1
        assert summary.followups_completed == 1
        assert summary.reminders_acted_on == 1
        assert summary.ledger_entries == 1
        assert "2026-11" in summary.note

        # 软删除真实事实与待办后，月报计数立即回落，不再统计回收站中条目
        await svc.soft_delete_entity(session, "fact", real_ids["fact"])
        await svc.soft_delete_entity(session, "todo", real_ids["todo"])
        after_delete = await svc.get_monthly_summary(session, month="2026-11")
        assert after_delete.facts_recorded == 0
        assert after_delete.followups_completed == 0
        assert after_delete.ledger_entries == 1

        # 空月份全 0
        empty_summary = await svc.get_monthly_summary(session, month="2025-01")
        assert empty_summary.persons_maintained == 0
        assert empty_summary.facts_recorded == 0

        # 非法月份格式校验
        with pytest.raises(AppError) as exc_info:
            await svc.get_monthly_summary(session, month="2026-13")
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


async def test_service_level_rls_isolation_across_two_users(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    ids_a = await _seed_real_records(user_a, month_date=date(2026, 12, 10))

    async with rls_session(user_a.id) as sess_a:
        await svc.soft_delete_entity(sess_a, "person", ids_a["person"])
        await svc.load_sample_workspace(sess_a, user_a.id)

    async with rls_session(user_b.id) as sess_b:
        # B 看不到 A 的回收站和示例数据
        assert await svc.list_trash(sess_b) == []
        preview_b = await svc.preview_clear_sample(sess_b)
        assert preview_b.total == 0

        # B 试图软删或恢复 A 的记录必须报 NOT_FOUND（RLS 屏蔽）
        with pytest.raises(AppError) as del_exc:
            await svc.soft_delete_entity(sess_b, "product", ids_a["product"])
        assert del_exc.value.code == ErrorCode.NOT_FOUND

        with pytest.raises(AppError) as res_exc:
            await svc.restore_trash_item(sess_b, "person", ids_a["person"])
        assert res_exc.value.code == ErrorCode.NOT_FOUND

        # B 清空示例不会影响 A 的示例
        await svc.clear_sample_workspace(sess_b)

    async with rls_session(user_a.id) as sess_a:
        preview_a = await svc.preview_clear_sample(sess_a)
        assert preview_a.counts.persons == 3
        assert preview_a.counts.products == 5


async def test_clear_sample_workspace_guards_all_cascade_tables_and_matches_preview(
    single_user: Account,
) -> None:
    """P0-2 & P1-1: 预览与清空共享可删除谓词，防护全部 CASCADE 表。"""
    from app.models.input import ChatSegment, RawInput
    from app.models.perception import PerceptionState
    from app.models.preference import InferredPreference
    from app.models.vector import VectorChunk

    async with rls_session(single_user.id) as session:
        await svc.load_sample_workspace(session, single_user.id)
        sample_persons = list(
            (await session.execute(select(Person).where(Person.is_sample.is_(True))))
            .scalars()
            .all()
        )
        sample_products = list(
            (await session.execute(select(Product).where(Product.is_sample.is_(True))))
            .scalars()
            .all()
        )
        assert len(sample_persons) == 3 and len(sample_products) == 5
        p_raw, p_pref = sample_persons[0], sample_persons[1]
        prod_pref = sample_products[0]
        assert p_raw.id and p_pref.id and prod_pref.id

        # 挂真实 RawInput + ChatSegment + VectorChunk 到 p_raw
        ri = RawInput(user_id=single_user.id, person_id=p_raw.id, kind="text", raw_text="真实对话")
        session.add(ri)
        await session.flush()
        assert ri.id is not None
        cs = ChatSegment(
            user_id=single_user.id,
            raw_input_id=ri.id,
            person_id=p_raw.id,
            speaker="other",
            content="真实消息",
            seq=1,
        )
        vc = VectorChunk(
            user_id=single_user.id,
            person_id=p_raw.id,
            scope="memory",
            content="真实记忆切片",
            source_type="raw_input",
            source_id=ri.id,
        )
        # 挂真实 PerceptionState + InferredPreference(同时引用 p_pref 与 prod_pref)
        ps = PerceptionState(user_id=single_user.id, person_id=p_pref.id, state="active")
        ip = InferredPreference(
            user_id=single_user.id,
            person_id=p_pref.id,
            kind="product",
            product_id=prod_pref.id,
            label="受保护推荐",
            reason="用户真实偏好",
            confidence=0.9,
        )
        session.add_all([cs, vc, ps, ip])
        await session.commit()

        preview = await svc.preview_clear_sample(session)
        assert preview.counts.persons == 1  # 仅未被引用的第 3 位示例人可删
        assert preview.counts.products == 4  # 仅未被引用的 4 件示例产品可删

        cleared = await svc.clear_sample_workspace(session)
        assert cleared.deleted == preview.counts
        assert cleared.total == preview.total

        # 被引用对象与其真实关联行 100% 完好
        assert await session.get(Person, p_raw.id) is not None
        assert await session.get(Person, p_pref.id) is not None
        assert await session.get(Product, prod_pref.id) is not None
        assert await session.get(RawInput, ri.id) is not None
        assert await session.get(InferredPreference, ip.id) is not None


async def test_purge_expired_trash_skips_parents_with_live_children(single_user: Account) -> None:
    """P0-3: purge_expired_trash 绝不级联删除仍有存活/未过期子记录的父行。"""
    from app.models.preference import InferredPreference

    ids = await _seed_real_records(single_user)
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

    async with rls_session(single_user.id) as session:
        person = await session.get(Person, ids["person"])
        event = await session.get(Event, ids["event"])
        product = await session.get(Product, ids["product"])
        assert person is not None and event is not None and product is not None

        # 全部标记为已过期，但它们仍有存活子记录（Fact/Reminder/InferredPreference）
        expired_at = now - timedelta(days=40)
        person.deleted_at = expired_at
        event.deleted_at = expired_at
        product.deleted_at = expired_at
        ip = InferredPreference(
            user_id=single_user.id,
            person_id=ids["person"],
            kind="product",
            product_id=ids["product"],
            label="关联推荐",
            reason="保护测试",
            confidence=0.8,
        )
        session.add_all([person, event, product, ip])
        await session.commit()

        purged = await svc.purge_expired_trash(session, days=30, now=now)
        assert purged["persons"] == 0
        assert purged["events"] == 0
        assert purged["products"] == 0
        assert await session.get(Person, ids["person"]) is not None
        assert await session.get(Event, ids["event"]) is not None
        assert await session.get(Product, ids["product"]) is not None
        assert await session.get(Fact, ids["fact"]) is not None


async def test_monthly_summary_excludes_soft_deleted_parent_and_uses_action_timestamps(
    single_user: Account,
) -> None:
    """P1-3: 软删除父联系人排除其子记录；persons_maintained 不用 Event.occurs_on。"""
    ids = await _seed_real_records(single_user, month_date=date(2026, 10, 15))
    async with rls_session(single_user.id) as session:
        # 新增一个创建于 9 月但 occurs_on 在 12 月的日程，不应算进 12 月 persons_maintained
        old_dt = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
        future_person = Person(
            user_id=single_user.id,
            nickname="九月建档客户",
            status="confirmed",
            created_at=old_dt,
        )
        session.add(future_person)
        await session.flush()
        assert future_person.id is not None
        future_ev = Event(
            user_id=single_user.id,
            person_id=future_person.id,
            type="birthday",
            title="预置生日",
            occurs_on=date(2026, 12, 20),
            status="confirmed",
            confirmed_at=old_dt,
            created_at=old_dt,
        )
        session.add(future_ev)
        await session.commit()

        dec_summary = await svc.get_monthly_summary(session, month="2026-12")
        assert dec_summary.persons_maintained == 0

        # 软删除 10 月联系人后，其名下未单独软删的 Fact/Todo/Ledger/Reminder 也不应计入 10 月月报
        await svc.soft_delete_entity(session, "person", ids["person"])
        oct_summary = await svc.get_monthly_summary(session, month="2026-10")
        assert oct_summary.persons_maintained == 0
        assert oct_summary.facts_recorded == 0
        assert oct_summary.followups_completed == 0
        assert oct_summary.reminders_acted_on == 0
        assert oct_summary.ledger_entries == 0


async def test_count_trash_returns_true_total_before_limit(single_user: Account) -> None:
    """P2: count_trash 返回不受 limit 截断的真实总数。"""
    ids = await _seed_real_records(single_user)
    async with rls_session(single_user.id) as session:
        for etype, eid in ids.items():
            await svc.soft_delete_entity(session, etype, eid)
        limited = await svc.list_trash(session, limit=2)
        total = await svc.count_trash(session)
        assert len(limited) == 2
        assert total == 6
