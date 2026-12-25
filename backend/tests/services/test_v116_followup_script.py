"""v1.1.6 服务层单测：双风格跟进话术生成、M4 严格 0-禁忌穿透校验与采纳反馈记录。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models.data_hub import TelemetryDailyRollup
from app.models.event import Event
from app.models.fact import Fact
from app.models.person import Person
from app.models.product import Product
from app.models.relationship import Relationship
from app.services import followup_script, vision
from tests.conftest import create_user, delete_users, rls_session


def test_validate_script_zero_taboo_blocks_explicit_and_implicit_leakage() -> None:
    # 1) 显性过敏词干（含否定句“不含坚果”在跟进话术中也严格拦截）
    ok_nut, hits_nut = followup_script.validate_script_zero_taboo(
        "这款礼盒不含坚果，您可以放心尝尝",
        taboos=["坚果过敏"],
        confirmed_contents=[],
    )
    assert ok_nut is False
    assert hits_nut

    # 2) 单字强禁忌词干（忌辣 -> 辣）
    ok_spicy, _ = followup_script.validate_script_zero_taboo(
        "最近上新了微辣口味的牛肉干，发您看看",
        taboos=["不吃辣"],
        confirmed_contents=[],
    )
    assert ok_spicy is False

    # 3) 隐性禁忌（养蓝猫 -> 香薰精油）
    ok_cat, _ = followup_script.validate_script_zero_taboo(
        "新到一款助眠香薰精油，晚上点着挺舒服的",
        taboos=[],
        confirmed_contents=["家里养了两只蓝猫，非常疼爱"],
    )
    assert ok_cat is False

    # 4) 隐性禁忌（控糖 -> 高糖/甜腻）
    ok_sugar, _ = followup_script.validate_script_zero_taboo(
        "这款高糖重油蛋糕很受欢迎",
        taboos=[],
        confirmed_contents=["医生建议控糖"],
    )
    assert ok_sugar is False

    # 5) 完全安全的温和话术应放行
    ok_clean, hits_clean = followup_script.validate_script_zero_taboo(
        "王姐，最近店里新到一款福鼎老白茶，顺手发您参考一下，不急。",
        taboos=["坚果过敏", "不吃辣"],
        confirmed_contents=["家里养了两只蓝猫", "平时喜欢喝白茶"],
    )
    assert ok_clean is True
    assert hits_clean == []


def test_p1_allergy_prefix_dui_yu_extracted_and_aligned_with_product_guard() -> None:
    terms = followup_script._extract_strict_taboo_terms(["对花生过敏", "对于芒果过敏", "于虾过敏"])
    assert "花生" in terms
    assert "芒果" in terms
    assert "虾" in terms

    # product_guard 同步提取「对/对于」前缀后的过敏词干
    guard_terms = followup_script.product_guard._extract_taboo_terms(["对花生过敏", "对于芒果过敏"])
    assert "花生" in guard_terms
    assert "芒果" in guard_terms

    ok_peanut, hits_peanut = followup_script.validate_script_zero_taboo(
        "给您带了点现烤花生酥，配茶刚好",
        taboos=["对花生过敏"],
        confirmed_contents=[],
    )
    assert ok_peanut is False
    assert any("花生" in h for h in hits_peanut)

    ok_mango, hits_mango = followup_script.validate_script_zero_taboo(
        "新到的鲜切芒果干挺甜的",
        taboos=["对于芒果过敏"],
        confirmed_contents=[],
    )
    assert ok_mango is False
    assert any("芒果" in h for h in hits_mango)

    # 隐性禁忌规则也应由「对花生过敏」触发
    ok_nut, _ = followup_script.validate_script_zero_taboo(
        "这款礼盒里有核桃和杏仁",
        taboos=["对花生过敏"],
        confirmed_contents=[],
    )
    assert ok_nut is False


@pytest.mark.asyncio
async def test_generate_followup_scripts_filters_taboo_products_and_blocks_leaking_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = create_user("fup")
    try:
        async with rls_session(user.id) as session:
            person = Person(
                user_id=user.id,
                nickname="林姐",
                persona_tags=["公司老板娘", "爱喝茶"],
                status="confirmed",
            )
            session.add(person)
            await session.flush()
            assert person.id is not None

            session.add(
                Relationship(
                    user_id=user.id,
                    person_id=person.id,
                    roles=["customer"],
                    stage="core",
                    taboo=["坚果过敏", "不喝酒"],
                    gift_budget_max=Decimal("500.00"),
                )
            )
            session.add_all(
                [
                    Fact(
                        user_id=user.id,
                        person_id=person.id,
                        content="家里养了一只英短蓝猫",
                        category="structure",
                        layer="meta",
                        confidence=0.95,
                        source_type="manual",
                        status="confirmed",
                    ),
                    Fact(
                        user_id=user.id,
                        person_id=person.id,
                        content="平时偏爱清淡口感的福鼎老白茶",
                        category="preference",
                        layer="attitude",
                        confidence=0.95,
                        source_type="manual",
                        status="confirmed",
                    ),
                    Fact(
                        user_id=user.id,
                        person_id=person.id,
                        content="绝对不能吃花生坚果",
                        category="taboo",
                        layer="meta",
                        confidence=0.99,
                        source_type="manual",
                        status="confirmed",
                    ),
                ]
            )
            session.add(
                Event(
                    user_id=user.id,
                    person_id=person.id,
                    type="custom",
                    title="新办公室乔迁茶会",
                    occurs_on=date.today() + timedelta(days=3),
                    status="confirmed",
                )
            )
            # 3 个商品：2 个违规（含坚果 + 含精油触碰养猫），1 个合规（老白茶）
            session.add_all(
                [
                    Product(
                        user_id=user.id,
                        name="每日坚果大礼包",
                        category="零食",
                        price_min=Decimal("128.00"),
                        status="active",
                        selling_points="精选核桃杏仁",
                        avoid_taboos=["坚果过敏"],
                    ),
                    Product(
                        user_id=user.id,
                        name="晚安香薰精油礼盒",
                        category="家居",
                        price_min=Decimal("268.00"),
                        status="active",
                        selling_points="天然植物精油舒缓助眠",
                        avoid_taboos=["养猫忌"],
                    ),
                    Product(
                        user_id=user.id,
                        name="福鼎老白茶伴手礼",
                        category="茶饮",
                        price_min=Decimal("298.00"),
                        price_max=Decimal("368.00"),
                        status="active",
                        selling_points="清甜回甘，适合办公室待客与公司老板娘自饮",
                        target_audience="公司老板娘、爱喝茶人群",
                    ),
                ]
            )
            await session.commit()

            # 模拟 LLM 恶意/失误输出包含禁忌词的话术，验证后置闸门 100% 拦截回退
            async def _leaking_llm(**_kwargs) -> dict[str, str]:
                return {
                    "warm": "林姐，最近听说您家小猫很可爱，点个香薰精油放松一下呀",
                    "recommend": "林姐，推荐一款不含坚果的新品，顺便喝点红酒配着",
                }

            monkeypatch.setattr(followup_script, "_try_llm_generate", _leaking_llm)

            res = await followup_script.generate_followup_scripts(
                session, person.id, style="both", use_llm=True
            )
            warm = res["scripts"]["warm"]
            rec = res["scripts"]["recommend"]

            # LLM 违规草稿已被丢弃，回退至严格零禁忌安全模板
            assert warm["source"] == "template"
            assert rec["source"] == "template"
            assert warm["taboo_checked"] is True
            assert rec["taboo_checked"] is True
            assert res["blocked_products_count"] >= 2

            # 仅推荐合规的「福鼎老白茶伴手礼」
            assert rec["recommended_product"] is not None
            assert rec["recommended_product"]["name"] == "福鼎老白茶伴手礼"

            # 零禁忌穿透硬断言
            for banned in ("坚果", "花生", "核桃", "杏仁", "精油", "香薰", "红酒", "酒精"):
                assert banned not in warm["text"]
                assert banned not in rec["text"]

            # 记录采纳反馈写入 telemetry_daily_rollups（零 PII）
            adopt_res = await followup_script.record_followup_adoption(
                session,
                user_id=user.id,
                person_id=person.id,
                style="recommend",
                action="adopt",
                product_id=rec["recommended_product"]["id"],
                edited=True,
            )
            assert adopt_res["recorded"] is True

            rollup = (
                await session.execute(
                    select(TelemetryDailyRollup).where(
                        TelemetryDailyRollup.channel == "recommend",
                        TelemetryDailyRollup.prompt_version == followup_script.PROMPT_VERSION,
                        TelemetryDailyRollup.model == "followup:recommend",
                    )
                )
            ).scalar_one()
            assert rollup.run_count == 1
            assert rollup.edited_count == 1
            assert rollup.extra_metrics["with_product_count"] == 1
            assert rollup.extra_metrics["actions"] == {"adopt": 1}

            # 再次写入走 ON CONFLICT DO UPDATE，验证 extra_metrics 原子累加不丢失
            await followup_script.record_followup_adoption(
                session,
                user_id=user.id,
                person_id=person.id,
                style="recommend",
                action="copy",
                product_id=rec["recommended_product"]["id"],
                edited=False,
            )
            await followup_script.record_followup_adoption(
                session,
                user_id=user.id,
                person_id=person.id,
                style="recommend",
                action="adopt",
                product_id=None,
                edited=False,
            )
            session.expire_all()
            rollup_after = (
                await session.execute(
                    select(TelemetryDailyRollup).where(
                        TelemetryDailyRollup.channel == "recommend",
                        TelemetryDailyRollup.prompt_version == followup_script.PROMPT_VERSION,
                        TelemetryDailyRollup.model == "followup:recommend",
                    )
                )
            ).scalar_one()
            assert rollup_after.run_count == 3
            assert rollup_after.accepted_count == 2
            assert rollup_after.edited_count == 1
            assert rollup_after.extra_metrics["actions"] == {"adopt": 2, "copy": 1}
            assert rollup_after.extra_metrics["with_product_count"] == 2
    finally:
        delete_users(user.id)


@pytest.mark.asyncio
async def test_generate_followup_scripts_when_all_products_blocked_does_not_fabricate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = create_user("fup2")
    monkeypatch.setattr(vision, "_providers", lambda: [])
    try:
        async with rls_session(user.id) as session:
            person = Person(user_id=user.id, nickname="陈总", status="confirmed")
            session.add(person)
            await session.flush()
            assert person.id is not None
            session.add(
                Relationship(
                    user_id=user.id,
                    person_id=person.id,
                    roles=["customer"],
                    taboo=["海鲜过敏"],
                )
            )
            session.add(
                Product(
                    user_id=user.id,
                    name="干贝海鲜大礼盒",
                    category="海味",
                    price_min=Decimal("199.00"),
                    status="active",
                    selling_points="精选海鲜干货",
                    avoid_taboos=["海鲜过敏"],
                )
            )
            await session.commit()

            res = await followup_script.generate_followup_scripts(
                session, person.id, style="recommend", use_llm=False
            )
            rec = res["scripts"]["recommend"]
            assert rec["recommended_product"] is None
            assert res["blocked_products_count"] >= 1
            assert "海鲜" not in rec["text"]
            assert "干贝" not in rec["text"]
    finally:
        delete_users(user.id)
