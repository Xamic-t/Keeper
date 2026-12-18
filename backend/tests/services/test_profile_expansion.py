"""T8：主体类型 / 三层数据 / 自定义字段 / 手填入口（D-27 / D-28 / D-29 / D-30）。"""

import pytest
from sqlalchemy import select

from app.core.errors import AppError, ErrorCode
from app.models.person import Person
from app.models.profile_field import MAX_PROFILE_FIELDS, MAX_REQUIRED_FIELDS, ProfileField
from app.services import facts as facts_service
from app.services import person as person_service
from app.services import profile_fields as fields_service
from tests.conftest import Account, rls_session


async def _person(user: Account, nickname: str = "王姐", **kwargs) -> int:
    async with rls_session(user.id) as session:
        summary = await person_service.create_person(
            session, user.id, nickname=nickname, roles=["ge_jie"], **kwargs
        )
    assert summary.person.id is not None
    return summary.person.id


async def test_subject_type_defaults_to_personal(single_user: Account) -> None:
    person_id = await _person(single_user)
    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
    assert person is not None and person.subject_type == "personal"


async def test_subject_type_can_be_set_and_updated(single_user: Account) -> None:
    person_id = await _person(single_user, subject_type="company")
    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
        assert person is not None and person.subject_type == "company"

    async with rls_session(single_user.id) as session:
        await person_service.update_person(session, person_id, {"subject_type": "decision_team"})
    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
    assert person is not None and person.subject_type == "decision_team"


async def test_manual_fact_is_confirmed_with_layer(single_user: Account) -> None:
    person_id = await _person(single_user)
    async with rls_session(single_user.id) as session:
        fact = await facts_service.create_manual_fact(
            session,
            user_id=single_user.id,
            person_id=person_id,
            content="交期比价格重要",
            category="preference",
            layer="attitude",
        )
    assert fact.status == "confirmed", "人自己填的，人就是确认者"
    assert fact.captured_by == "manual"
    assert fact.captured_at is not None
    assert fact.layer == "attitude"


async def test_profile_fields_limit(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        for index in range(MAX_PROFILE_FIELDS):
            await fields_service.create_field(
                session,
                single_user.id,
                key=f"f{index}",
                label=f"字段{index}",
                type_="text",
            )

    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError) as exc:
            await fields_service.create_field(
                session, single_user.id, key="overflow", label="超出", type_="text"
            )
    assert exc.value.code is ErrorCode.INVALID_STATE


async def test_required_fields_limit(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        for index in range(MAX_REQUIRED_FIELDS):
            await fields_service.create_field(
                session,
                single_user.id,
                key=f"r{index}",
                label=f"必填{index}",
                type_="text",
                required=True,
            )

    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError):
            await fields_service.create_field(
                session,
                single_user.id,
                key="r-more",
                label="再一个必填",
                type_="text",
                required=True,
            )


async def test_duplicate_key_is_rejected(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        await fields_service.create_field(
            session, single_user.id, key="wechat", label="微信", type_="text"
        )
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError):
            await fields_service.create_field(
                session, single_user.id, key="wechat", label="微信2", type_="text"
            )


async def test_soft_disable_keeps_values(single_user: Account) -> None:
    person_id = await _person(single_user)
    async with rls_session(single_user.id) as session:
        field = await fields_service.create_field(
            session, single_user.id, key="hobby", label="爱好", type_="text"
        )
        field_id = field.id
    assert field_id is not None

    async with rls_session(single_user.id) as session:
        person = await session.get(Person, person_id)
        assert person is not None
        person.profile = {"hobby": "钓鱼"}
        session.add(person)
        await session.commit()

    async with rls_session(single_user.id) as session:
        await fields_service.update_field(session, field_id, is_active=False)

    async with rls_session(single_user.id) as session:
        active = await fields_service.list_fields(session)
        every = await fields_service.list_fields(session, include_inactive=True)
        person = await session.get(Person, person_id)
    assert all(item.id != field_id for item in active), "停用后不在启用列表里"
    assert any(item.id == field_id for item in every), "停用不删除"
    assert person is not None and person.profile == {"hobby": "钓鱼"}, "历史值必须保住"


async def test_invalid_layer_is_rejected(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError):
            await fields_service.create_field(
                session, single_user.id, key="bad", label="坏层", type_="text", layer="bogus"
            )


async def test_profile_field_rows_are_isolated(single_user: Account) -> None:
    """RLS：另一个用户看不到这些定义。"""
    from tests.conftest import create_user, delete_users

    other = create_user("pf")
    try:
        async with rls_session(single_user.id) as session:
            await fields_service.create_field(
                session, single_user.id, key="mine", label="我的", type_="text"
            )
        async with rls_session(other.id) as session:
            rows = list((await session.execute(select(ProfileField))).scalars().all())
        assert rows == []
    finally:
        delete_users(other.id)


async def test_reactivating_required_field_enforces_cap_r08(single_user: Account) -> None:
    """R-08：停用必填字段 → 新建占满 5 个必填 → 再启用旧必填必须被拦下。"""
    async with rls_session(single_user.id) as session:
        first = await fields_service.create_field(
            session, single_user.id, key="req_0", label="必填0", type_="text", required=True
        )
        assert first.id is not None
        await fields_service.update_field(session, first.id, is_active=False)
        for idx in range(1, fields_service.MAX_REQUIRED_FIELDS + 1):
            await fields_service.create_field(
                session,
                single_user.id,
                key=f"req_{idx}",
                label=f"必填{idx}",
                type_="text",
                required=True,
            )
        with pytest.raises(AppError) as exc_info:
            await fields_service.update_field(session, first.id, is_active=True)
        assert exc_info.value.status_code == 400
