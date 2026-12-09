"""第 3 轮回归：标签分两类 + 角色两级 + 综述自动更新（`docs/50` C1/C2/D1/D2/D9）。

钉住五件事：
  ① 派生标签只来自 structure / preference——「最近睡得晚」这类短期状态不再成标签；
  ② 人设标签可增删改 / 置顶，同人同标签唯一，每人 ≤20；
  ③ 人列表标签 = 人设标签 + 最多 2 个 preference 派生标签；
  ④ 角色不再写死白名单：已知值 + 自定义都能存，非法值（空 / 超长 / 超量）被拒；
  ⑤ 确认事实后综述会**异步**重写，模型挂了保留旧文案。
"""

import asyncio

import pytest

from app.core.errors import AppError
from app.models.fact import Fact
from app.models.person import Person
from app.services import confirm as confirm_service
from app.services import person as person_service
from app.services import person_tag as tag_service
from app.services import profile as profile_service
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def _person(user: Account, nickname: str) -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["customer"])
    assert summary.person.id is not None
    return summary.person.id


async def _fact(user: Account, person_id: int, content: str, category: str) -> int:
    async with rls_session(user.id) as session:
        fact = Fact(
            user_id=user.id,
            person_id=person_id,
            content=content,
            category=category,
            confidence=0.9,
            source_type="manual",
            status="pending",
        )
        session.add(fact)
        await session.commit()
        assert fact.id is not None
        return fact.id


# ── C1/C2 派生收紧 ─────────────────────────────────────────


async def test_short_term_states_are_not_derived_into_tags(single_user: Account) -> None:
    person_id = await _person(single_user, "小赵")
    situation = await _fact(single_user, person_id, "最近在装修房子", "situation")
    mood = await _fact(single_user, person_id, "今天有点失落", "mood")
    structure = await _fact(single_user, person_id, "做建材生意", "structure")

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_fact(session, situation, single_user.id)
        await confirm_service.confirm_fact(session, mood, single_user.id)
        await confirm_service.confirm_fact(session, structure, single_user.id)

    async with rls_session(single_user.id) as session:
        derived = await person_service.derived_tags(session, person_id)

    assert "装修" not in "".join(derived)
    assert any("建材" in value for value in derived), "structure 仍然要派生标签"


# ── 人设标签 ───────────────────────────────────────────────


async def test_person_tag_crud_and_pin(single_user: Account) -> None:
    person_id = await _person(single_user, "王姐")

    async with rls_session(single_user.id) as session:
        tag = await tag_service.create_tag(
            session, single_user.id, person_id, label="经销商", category="role"
        )
        tag_id = tag.id or 0

    async with rls_session(single_user.id) as session:
        await tag_service.create_tag(
            session, single_user.id, person_id, label="高净值", category="wealth", is_pinned=True
        )
        rows = await tag_service.list_tags(session, person_id)
    assert [row.label for row in rows] == ["高净值", "经销商"], "置顶的排前面"

    async with rls_session(single_user.id) as session:
        renamed = await tag_service.update_tag(
            session, person_id, tag_id, {"label": "一级经销商"}
        )
    assert renamed.label == "一级经销商"

    async with rls_session(single_user.id) as session:
        await tag_service.delete_tag(session, person_id, tag_id)
        rows = await tag_service.list_tags(session, person_id)
    assert [row.label for row in rows] == ["高净值"]


async def test_duplicate_tag_is_conflict(single_user: Account) -> None:
    person_id = await _person(single_user, "王姐")
    async with rls_session(single_user.id) as session:
        await tag_service.create_tag(session, single_user.id, person_id, label="经销商")
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError) as info:
            await tag_service.create_tag(session, single_user.id, person_id, label="经销商")
    assert info.value.status_code == 409


async def test_tag_limit_per_person(single_user: Account) -> None:
    person_id = await _person(single_user, "王姐")
    async with rls_session(single_user.id) as session:
        for index in range(tag_service.MAX_TAGS_PER_PERSON):
            await tag_service.create_tag(
                session, single_user.id, person_id, label=f"标签{index}"
            )
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError) as info:
            await tag_service.create_tag(session, single_user.id, person_id, label="再一个")
    assert info.value.status_code == 400


async def test_list_tags_show_persona_then_two_preferences(single_user: Account) -> None:
    """列表口径：人设标签在前，派生 preference 最多补 2 个。"""
    person_id = await _person(single_user, "小赵")
    for content in ("喜欢白茶", "喜欢普洱", "喜欢岩茶"):
        fact_id = await _fact(single_user, person_id, content, "preference")
        async with rls_session(single_user.id) as session:
            await confirm_service.confirm_fact(session, fact_id, single_user.id)

    async with rls_session(single_user.id) as session:
        await tag_service.create_tag(
            session, single_user.id, person_id, label="经销商", category="role", is_pinned=True
        )
        items, _total = await person_service.list_persons(session, offset=0, limit=20)

    summary = next(item for item in items if item.person.id == person_id)
    assert summary.tags[0] == "经销商"
    assert len(summary.tags) <= 3, "人设标签 + 最多 2 个偏好"
    assert set(summary.tags) <= {"经销商", "白茶", "普洱", "岩茶"}, summary.tags


# ── D1 角色 ────────────────────────────────────────────────


async def test_custom_role_is_accepted(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        summary = await create_person(
            session, single_user.id, nickname="李总", roles=["decision_maker", "商会会长"]
        )
    assert summary.relationship.roles == ["decision_maker", "商会会长"]


# ── D2 综述自动更新 ────────────────────────────────────────


async def test_confirm_fact_triggers_summary_refresh(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    person_id = await _person(single_user, "小赵")
    fact_id = await _fact(single_user, person_id, "喜欢白茶", "preference")

    calls: list[int] = []

    async def _fake_rewrite(session, person_id_: int) -> str:  # noqa: ANN001, ANN202
        calls.append(person_id_)
        person = await session.get(Person, person_id_)
        assert person is not None
        person.summary = "重写后的综述"
        person.summary_stale = False
        session.add(person)
        await session.commit()
        return person.summary

    monkeypatch.setattr(profile_service, "rewrite_summary", _fake_rewrite)

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_fact(session, fact_id, single_user.id)

    # 确认接口不能等模型：让出一次事件循环即可
    for _ in range(50):
        if calls:
            break
        await asyncio.sleep(0.02)
    assert calls == [person_id], "确认事实后必须异步触发一次综述重写"

    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
    assert person is not None
    assert person.summary == "重写后的综述"
    assert person.summary_stale is False


async def test_summary_refresh_failure_keeps_old_text(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型挂了：保留旧文案，stale 保持 True（用户还能手动点「重写」）。"""
    person_id = await _person(single_user, "小赵")
    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
        assert person is not None
        person.summary = "旧的综述"
        session.add(person)
        await session.commit()

    async def _boom(session, person_id_: int) -> str:  # noqa: ANN001, ANN202
        raise AppError("AI_UPSTREAM_ERROR", "模型挂了", status_code=502)

    monkeypatch.setattr(profile_service, "rewrite_summary", _boom)

    task = await profile_service.schedule_summary_refresh(single_user.id, person_id)
    assert task is not None
    await task

    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
    assert person is not None
    assert person.summary == "旧的综述"
