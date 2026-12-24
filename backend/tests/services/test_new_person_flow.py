"""D-11：AI 抽出的新人先待确认；熟人按昵称/别名合并。

对应 `docs/29` D-11（用户 2026-12-08 拍板 B「加」）、`ARCHITECTURE` v3.6 §23.7、
`docs/06` §14.2。

三条口径：
  ① 候选名单里没命中 → 建 `persons.status='pending'`，**不进人列表 / 档案 / 助理找人**
  ② 命中（昵称或别名相同）→ 直接挂过去（熟人自动合并）
  ③ 确认后才进档案；驳回 = 删掉这个 pending 人，名下 pending 事实级联删除
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.person import Person
from app.services import confirm as confirm_service
from app.services import extract as extract_service
from app.services import person as person_service
from tests.conftest import Account, rls_session


async def _confirmed(user: Account, nickname: str, *, aliases: list[str] | None = None) -> int:
    async with rls_session(user.id) as session:
        summary = await person_service.create_person(
            session, user.id, nickname=nickname, roles=["ge_jie"], aliases=aliases
        )
    assert summary.person.id is not None
    return summary.person.id


async def _pending(user: Account, nickname: str, *, confidence: float = 0.6) -> int:
    async with rls_session(user.id) as session:
        summary = await person_service.create_person(
            session,
            user.id,
            nickname=nickname,
            roles=["ge_jie"],
            status="pending",
            detected_name_confidence=confidence,
        )
    assert summary.person.id is not None
    return summary.person.id


async def _pending_fact(user: Account, person_id: int, content: str = "喜欢白茶") -> int:
    async with rls_session(user.id) as session:
        fact = Fact(
            user_id=user.id,
            person_id=person_id,
            content=content,
            category="preference",
            confidence=0.8,
            source_type="screenshot",
            source_id=1,
            status="pending",
        )
        session.add(fact)
        await session.commit()
        assert fact.id is not None
        return fact.id


# ── 解析层 ────────────────────────────────────────────────────────


def test_parse_result_reads_detected_name_and_layer() -> None:
    raw = {
        "is_chat": True,
        "person_id": None,
        "detected_name": "  小李 ",
        "detected_name_confidence": 0.66,
        "segments": [],
        "facts": [
            {
                "content": "小李在做建材生意",
                "category": "structure",
                "layer": "meta",
                "confidence": 0.8,
                "evidence": "我在做建材",
            },
            {
                "content": "觉得 B2B 平台没用",
                "category": "preference",
                "layer": "attitude",
                "confidence": 0.7,
                "evidence": "平台没用",
            },
            {
                "content": "层填错的条目",
                "category": "preference",
                "layer": "bogus",
                "confidence": 0.7,
                "evidence": "随便",
            },
        ],
        "events": [],
        "ledgers": [],
    }

    result = extract_service.parse_result(raw, candidates=[])

    assert result.detected_name == "小李"
    assert result.detected_name_confidence == pytest.approx(0.66)
    assert [fact.layer for fact in result.facts] == ["meta", "attitude", None], (
        "非法 layer 要落成 None，不能写进库"
    )


# ── 熟人合并 ──────────────────────────────────────────────────────


async def test_resolve_by_name_matches_nickname_and_alias(single_user: Account) -> None:
    person_id = await _confirmed(single_user, "王姐", aliases=["王丽"])

    async with rls_session(single_user.id) as session:
        assert await person_service.resolve_by_name(session, "王姐") == person_id
        assert await person_service.resolve_by_name(session, " 王丽 ") == person_id
        assert await person_service.resolve_by_name(session, "不存在的人") is None


async def test_pending_person_is_not_matched(single_user: Account) -> None:
    """pending 的人不能再被拿去合并下一条截图，否则会挂在一个还没确认的壳上。"""
    await _pending(single_user, "小张")

    async with rls_session(single_user.id) as session:
        assert await person_service.resolve_by_name(session, "小张") is None


async def test_resolve_or_create_makes_pending_person(single_user: Account) -> None:
    """v1.1.0 默认直写 confirmed（仍落 pool）；显式 auto_confirm=False 建 pending。"""
    result = extract_service.ExtractionResult(detected_name="小赵", detected_name_confidence=0.5)

    async with rls_session(single_user.id) as session:
        person_id = await extract_service._resolve_or_create_person(session, single_user.id, result)

    assert person_id is not None
    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
    assert person is not None
    assert person.status == "confirmed"
    assert person.nickname == "小赵"
    assert person.detected_name_confidence == pytest.approx(0.5)

    legacy_result = extract_service.ExtractionResult(
        detected_name="小钱", detected_name_confidence=0.4
    )
    async with rls_session(single_user.id) as session:
        legacy_id = await extract_service._resolve_or_create_person(
            session, single_user.id, legacy_result, auto_confirm=False
        )
    assert legacy_id is not None
    async with rls_session(single_user.id) as session:
        legacy_person = await session.get(Person, legacy_id)
    assert legacy_person is not None
    assert legacy_person.status == "pending"


async def test_resolve_or_create_reuses_existing_person(single_user: Account) -> None:
    existing = await _confirmed(single_user, "王姐")
    result = extract_service.ExtractionResult(detected_name="王姐")

    async with rls_session(single_user.id) as session:
        person_id = await extract_service._resolve_or_create_person(session, single_user.id, result)

    assert person_id == existing, "熟人应该合并到已有档案"


# ── 可见性与确认 ──────────────────────────────────────────────────


async def test_pending_person_hidden_from_list_and_detail(single_user: Account) -> None:
    person_id = await _pending(single_user, "小张")

    async with rls_session(single_user.id) as session:
        items, total = await person_service.list_persons(session, offset=0, limit=20)
    assert total == 0 and items == [], "待确认的人不该出现在人列表"

    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError):
            await person_service.get_person_detail(session, person_id)


async def test_pending_person_appears_in_confirmation_queue(single_user: Account) -> None:
    person_id = await _pending(single_user, "小张")
    await _pending_fact(single_user, person_id)

    async with rls_session(single_user.id) as session:
        groups = await confirm_service.list_confirmations(session)

    kinds = {item.kind for group in groups for item in group.items}
    assert "new_person" in kinds, "新人必须出现在确认队列里"
    assert "fact" in kinds, "同一个人名下的事实与新人卡放在同一组"


async def test_confirm_person_makes_them_visible(single_user: Account) -> None:
    person_id = await _pending(single_user, "小张")

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_person(session, person_id)

    async with rls_session(single_user.id) as session:
        items, total = await person_service.list_persons(session, offset=0, limit=20)
        person = await session.get(Person, person_id)
    assert total == 1
    assert person is not None and person.status == "confirmed"


async def test_reject_person_deletes_pending_person_and_facts(single_user: Account) -> None:
    person_id = await _pending(single_user, "小张")
    fact_id = await _pending_fact(single_user, person_id)

    async with rls_session(single_user.id) as session:
        await confirm_service.reject_person(session, person_id)

    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
        fact = await session.get(Fact, fact_id)
    assert person is None, "驳回 = 删掉这个 pending 人"
    assert fact is None, "名下 pending 事实要级联删除"


async def test_confirm_person_twice_is_rejected(single_user: Account) -> None:
    person_id = await _pending(single_user, "小张")

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_person(session, person_id)
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError):
            await confirm_service.confirm_person(session, person_id)


async def test_captured_by_is_recorded_for_extracted_facts(single_user: Account) -> None:
    """D-28：抽取落库的事实必须能回答「谁采的、什么时候采的」。"""
    person_id = await _confirmed(single_user, "王姐")
    async with rls_session(single_user.id) as session:
        session.add(
            Fact(
                user_id=single_user.id,
                person_id=person_id,
                content="交期比价格重要",
                category="preference",
                layer="attitude",
                captured_by="ai_pending",
                captured_at=datetime.now(UTC),
                confidence=0.8,
                source_type="screenshot",
                source_id=1,
                status="pending",
            )
        )
        await session.commit()

    async with rls_session(single_user.id) as session:
        row = (
            await session.execute(select(Fact).where(Fact.person_id == person_id))
        ).scalar_one()
    assert row.layer == "attitude"
    assert row.captured_by == "ai_pending"
    assert row.captured_at is not None


async def test_list_confirmations_by_raw_input_includes_linked_pending_person_and_status(
    two_users: tuple[Account, Account],
) -> None:
    """按 raw_input_id 过滤时必须带出关联的 pending 新人，标明 person_status，且受 RLS 隔离。"""
    user_a, user_b = two_users
    pending_a = await _pending(user_a, "小赵", confidence=0.82)
    other_pending = await _pending(user_a, "无关新人", confidence=0.7)
    confirmed_c = await _confirmed(user_a, "熟客王姐")

    async with rls_session(user_a.id) as session:
        # 仅产生 pending 新人、没有抽取事实的材料：以前按 raw_input_id 查会返回 []
        raw_new_only = RawInput(
            user_id=user_a.id, person_id=pending_a, kind="screenshot", status="done"
        )
        raw_other = RawInput(
            user_id=user_a.id, person_id=other_pending, kind="screenshot", status="done"
        )
        raw_confirmed = RawInput(
            user_id=user_a.id,
            person_id=confirmed_c,
            kind="text",
            raw_text="爱喝龙井",
            status="done",
        )
        session.add_all([raw_new_only, raw_other, raw_confirmed])
        await session.flush()
        session.add(
            Fact(
                user_id=user_a.id,
                person_id=confirmed_c,
                content="爱喝龙井",
                category="preference",
                confidence=0.9,
                source_type="text",
                source_id=raw_confirmed.id,
                status="pending",
            )
        )
        await session.commit()
        raw_new_id = raw_new_only.id
        raw_confirmed_id = raw_confirmed.id
    assert raw_new_id is not None and raw_confirmed_id is not None

    async with rls_session(user_a.id) as session:
        groups_pending = await confirm_service.list_confirmations(session, raw_input_id=raw_new_id)
        groups_confirmed = await confirm_service.list_confirmations(
            session, raw_input_id=raw_confirmed_id
        )

    assert len(groups_pending) == 1
    assert groups_pending[0].person_id == pending_a
    assert groups_pending[0].person_status == "pending"
    assert [(it.kind, it.id) for it in groups_pending[0].items] == [("new_person", pending_a)]

    assert len(groups_confirmed) == 1
    assert groups_confirmed[0].person_id == confirmed_c
    assert groups_confirmed[0].person_status == "confirmed"
    assert [it.kind for it in groups_confirmed[0].items] == ["fact"]

    # 双账号 RLS 隔离：user_b 传 user_a 的 raw_input_id 拿不到任何数据
    async with rls_session(user_b.id) as session:
        cross_groups = await confirm_service.list_confirmations(session, raw_input_id=raw_new_id)
    assert cross_groups == []
