"""Batch M4 单客「以人找货」推品引擎与三触点单测（PRD §7 第一阶段验收）。"""

import math
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.config import settings
from app.models.event import Event
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import assistant_token, embedding, rag
from app.services import preference_inference as pref_service
from app.services import product as product_service
from app.services import reminder as reminder_service
from app.services.vision import ModelReply, vision
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


def _norm_vec(slots: dict[int, float]) -> list[float]:
    vec = [0.0] * 1024
    for idx, val in slots.items():
        vec[idx] = val
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


def _reply(parsed: dict[str, object]) -> ModelReply:
    return ModelReply(parsed=parsed, raw="{}", provider="fake", model="fake")


@pytest.fixture(autouse=True)
def _reset_cooldown() -> None:
    pref_service.clear_refresh_cooldowns()


async def test_prd_m4_four_hard_gates_archive_cascade_and_zero_fact_pollution(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PRD §7：咖啡+控糖+坚果过敏推品四道硬闸门、1秒下架止推、删除级联、忽略拦截、零污染。"""
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for item in texts:
            if any(k in item for k in ("乌龙", "咖啡", "巴斯克", "黑巧", "拿铁", "甜点", "低糖")):
                out.append(_norm_vec({1: 1.0}))
            else:
                out.append(_norm_vec({50: 1.0}))
        return out

    monkeypatch.setattr(embedding, "embed", fake_embed)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="林小姐")
        session.add(person)
        await session.flush()
        assert person.id is not None
        session.add(
            Relationship(
                user_id=single_user.id,
                person_id=person.id,
                circle="core",
                gift_budget_min=Decimal("50"),
                gift_budget_max=Decimal("150"),
                taboo=["坚果过敏"],
            )
        )

        # 3 条已确认偏好（高内聚）+ 1 条隐性控糖事实
        f1 = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="平时特别爱喝手冲咖啡配下午茶甜点",
            category="preference",
            layer="attitude",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f2 = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="喜欢黑巧和乌龙茶风味的低糖巴斯克蛋糕",
            category="preference",
            layer="attitude",
            confidence=0.92,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f3 = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="经常点低糖咖啡搭档甜点",
            category="preference",
            layer="attitude",
            confidence=0.90,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f_sugar = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="最近在严格控糖，医生交代少吃高糖甜食",
            category="situation",
            layer="behavior",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        # 近 1 年已买过「低糖拿铁卷」→ 应被防重闸门拦截
        recent_buy = Ledger(
            user_id=single_user.id,
            person_id=person.id,
            direction="in",
            kind="order",
            amount=Decimal("68.00"),
            occurred_at=date.today(),
            note="复购低糖拿铁卷两盒",
            status="confirmed",
        )
        session.add_all([f1, f2, f3, f_sugar, recent_buy])
        await session.commit()
        for f in (f1, f2, f3, f_sugar):
            await rag.index_fact(session, f)

        # 构建 7 款商品分别考验四道闸门
        p_ok1 = await product_service.create_product(
            session,
            single_user.id,
            name="0蔗糖乌龙巴斯克",
            category="日常烘焙",
            price_min=Decimal("68"),
            status="active",
            selling_points="0蔗糖乌龙茶风味，绝配手冲咖啡",
            avoid_taboos=["含乳制品"],
        )
        p_ok2 = await product_service.create_product(
            session,
            single_user.id,
            name="限定黑巧咖啡曲奇",
            category="伴手礼盒",
            price_min=Decimal("98"),
            status="seasonal",
            selling_points="无糖黑巧，咖啡搭档",
            avoid_taboos=[],
        )
        p_nut = await product_service.create_product(
            session,
            single_user.id,
            name="夏威夷果咖啡塔",
            category="日常烘焙",
            price_min=Decimal("88"),
            status="active",
            selling_points="焦糖夏威夷果咖啡风味",
            avoid_taboos=["含坚果"],
        )
        p_sugar = await product_service.create_product(
            session,
            single_user.id,
            name="焦糖布丁咖啡卷",
            category="日常烘焙",
            price_min=Decimal("58"),
            status="active",
            selling_points="浓郁焦糖甜点",
            avoid_taboos=["高糖"],
        )
        p_budget = await product_service.create_product(
            session,
            single_user.id,
            name="尊享黑巧咖啡礼篮",
            category="企业礼盒",
            price_min=Decimal("320"),  # > 150 * 1.5 = 225 → 预算剔除
            status="active",
            selling_points="0蔗糖精品咖啡礼盒",
            avoid_taboos=[],
        )
        p_archived = await product_service.create_product(
            session,
            single_user.id,
            name="已下架乌龙咖啡蛋糕",
            category="日常烘焙",
            price_min=Decimal("78"),
            status="archived",
            selling_points="0蔗糖咖啡搭档",
            avoid_taboos=[],
        )
        p_bought = await product_service.create_product(
            session,
            single_user.id,
            name="低糖拿铁卷",
            category="日常烘焙",
            price_min=Decimal("68"),
            status="active",
            selling_points="0蔗糖咖啡卷",
            avoid_taboos=[],
        )

        facts_before = (await session.execute(select(func.count(Fact.id)))).scalar_one()
        chunks_before = (await session.execute(select(func.count(VectorChunk.id)))).scalar_one()

        captured_prompts: list[str] = []

        async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
            captured_prompts.append(prompt)
            # 故意混入一个未过闸门的坚果品 id，验证后置校验也会兜底拦截
            return _reply(
                {
                    "suggestions": [
                        {
                            "kind": "product",
                            "product_id": p_ok1.id,
                            "label": p_ok1.name,
                            "reason": "基于她爱喝手冲咖啡且喜欢乌龙巴斯克，这款 0 蔗糖无坚果很契合",
                            "evidence_fact_ids": [f1.id, f2.id],
                            "confidence": 0.91,
                        },
                        {
                            "kind": "product",
                            "product_id": p_ok2.id,
                            "label": p_ok2.name,
                            "reason": "季节限定黑巧曲奇配咖啡合适，无糖无坚果",
                            "evidence_fact_ids": [f2.id, f3.id],
                            "confidence": 0.85,
                        },
                        {
                            "kind": "product",
                            "product_id": p_nut.id,
                            "label": p_nut.name,
                            "reason": "尝试偷渡坚果商品",
                            "evidence_fact_ids": [f1.id],
                            "confidence": 0.99,
                        },
                    ]
                }
            )

        monkeypatch.setattr(vision, "extract", fake_extract)

        recs = await pref_service.refresh_inferred_preferences(
            session, single_user.id, person.id, respect_cooldown=False
        )
        # 四道闸门校验：product_candidates 里绝不出现坚果/高糖/超预算/已下架/近期已买商品
        assert len(captured_prompts) == 1
        prompt_text = captured_prompts[0]
        candidates_section = prompt_text.split('"product_candidates":', 1)[1].split(
            '"catalog_candidates":', 1
        )[0]
        for forbidden in (p_nut.name, p_sugar.name, p_budget.name, p_archived.name, p_bought.name):
            assert forbidden not in candidates_section

        # 只落库 2 条合规自有商品软建议
        assert [r.label for r in recs] == ["0蔗糖乌龙巴斯克", "限定黑巧咖啡曲奇"]
        assert all(r.kind == "product" and r.product_id is not None for r in recs)
        assert recs[0].price_label == "¥68" and recs[0].is_seasonal is False
        assert recs[1].price_label == "¥98" and recs[1].is_seasonal is True
        assert set(recs[0].evidence_fact_ids) == {f1.id, f2.id}

        # SQL 验证 facts 与 vector_chunks 零污染
        facts_after = (await session.execute(select(func.count(Fact.id)))).scalar_one()
        chunks_after = (await session.execute(select(func.count(VectorChunk.id)))).scalar_one()
        assert facts_after == facts_before
        assert chunks_after == chunks_before

        # 下架 1 秒止推：把 p_ok1 切为 archived → list_active_preferences 立刻不再返回它
        assert p_ok1.id is not None and p_ok2.id is not None
        await product_service.update_product(session, p_ok1.id, {"status": "archived"})
        after_archive = await pref_service.list_active_preferences(session, person.id)
        assert [r.label for r in after_archive] == ["限定黑巧咖啡曲奇"]

        # 点「不感兴趣」后，刷新时同类语义词（同向量）也被拦截
        await pref_service.dismiss_preference(session, after_archive[0].id or 0)
        await product_service.update_product(session, p_ok1.id, {"status": "active"})
        recs_after_dismiss = await pref_service.refresh_inferred_preferences(
            session, single_user.id, person.id, respect_cooldown=False
        )
        # fake_embed 对所有咖啡/乌龙/黑巧返回同向量（cos=1.0 >= 0.85），验证语义防重生效
        assert recs_after_dismiss == []

        # 删除商品自动 ON DELETE CASCADE 清理指向它的软建议
        await product_service.delete_product(session, p_ok2.id)
        left_for_p2 = (
            await session.execute(
                select(InferredPreference).where(InferredPreference.product_id == p_ok2.id)
            )
        ).scalars().all()
        assert left_for_p2 == []


async def test_reminder_v3_injects_products_for_core_and_not_pool(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """触点二：v3 提醒在核心圈注入高匹配在售自有产品，泛客池不注入；旧 prompt 原封不动。"""
    prompts_dir = Path(__file__).resolve().parents[2] / "prompts"
    assert (prompts_dir / "v1_infer_preference.md").exists()
    assert (prompts_dir / "v2_reminder.md").exists()
    assert (prompts_dir / "v3_reminder.md").exists()
    assert (prompts_dir / "v4_reminder.md").exists()
    assert (prompts_dir / "v5_reminder.md").exists()
    assert pref_service.PROMPT_VERSION == "v2"
    assert reminder_service.PROMPT_VERSION == "v5"

    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    async with rls_session(single_user.id) as session:
        p_core = Person(user_id=single_user.id, nickname="核心客")
        p_pool = Person(user_id=single_user.id, nickname="泛客")
        session.add_all([p_core, p_pool])
        await session.flush()
        assert p_core.id is not None and p_pool.id is not None
        session.add_all(
            [
                Relationship(user_id=single_user.id, person_id=p_core.id, circle="core"),
                Relationship(user_id=single_user.id, person_id=p_pool.id, circle="pool"),
            ]
        )
        prod = await product_service.create_product(
            session,
            single_user.id,
            name="无糖抹茶卷",
            category="烘焙",
            price_min=Decimal("78"),
            status="active",
        )
        session.add_all(
            [
                InferredPreference(
                    user_id=single_user.id,
                    person_id=p_core.id,
                    kind="product",
                    product_id=prod.id,
                    label=prod.name,
                    price_label="¥78",
                    reason="她爱抹茶且控糖",
                    evidence_fact_ids=[1],
                    confidence=0.9,
                    status="active",
                ),
                InferredPreference(
                    user_id=single_user.id,
                    person_id=p_pool.id,
                    kind="product",
                    product_id=prod.id,
                    label=prod.name,
                    price_label="¥78",
                    reason="泛客临时记录",
                    evidence_fact_ids=[1],
                    confidence=0.9,
                    status="active",
                ),
            ]
        )
        ev_core = Event(
            user_id=single_user.id,
            person_id=p_core.id,
            type="birthday",
            title="生日",
            occurs_on=date.today(),
            status="confirmed",
        )
        ev_pool = Event(
            user_id=single_user.id,
            person_id=p_pool.id,
            type="custom",
            title="回访",
            occurs_on=date.today(),
            status="confirmed",
        )
        session.add_all([ev_core, ev_pool])
        await session.commit()

        seen_prompts: list[str] = []

        async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
            seen_prompts.append(prompt)
            return _reply(
                {
                    "headline": "快到了",
                    "suggestion": "顺便带一盒无糖抹茶卷",
                    "reasons": ["因为她喜欢抹茶且控糖"],
                    "script": "最近新烤了无糖抹茶卷，改天顺路带给你尝尝",
                    "degraded": False,
                }
            )

        monkeypatch.setattr(vision, "extract", fake_extract)
        await reminder_service.generate_content(session, ev_core, p_core.id, "d3", 3)
        await reminder_service.generate_content(session, ev_pool, p_pool.id, "d3", 3)

        assert "无糖抹茶卷" in seen_prompts[0]
        assert "无糖抹茶卷" not in seen_prompts[1]


async def test_assistant_product_endpoints_pool_temporary_and_rls(
    two_users: tuple[Account, Account], monkeypatch: pytest.MonkeyPatch
) -> None:
    """触点三：助理 /products、/persons/{id}/recommendations、分层 /search 与双账号 RLS 404。"""
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr(""))
    user_a, user_b = two_users

    async with rls_session(user_a.id) as session:
        pool_person = Person(user_id=user_a.id, nickname="泛客赵先生")
        session.add(pool_person)
        await session.flush()
        assert pool_person.id is not None
        session.add(Relationship(user_id=user_a.id, person_id=pool_person.id, circle="pool"))
        facts = [
            Fact(
                user_id=user_a.id,
                person_id=pool_person.id,
                content=txt,
                category="preference",
                layer="attitude",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            )
            for txt in ("喜欢喝美式咖啡", "常买低糖蛋糕配咖啡", "偏爱乌龙茶点心")
        ]
        session.add_all(facts)
        prod_active = await product_service.create_product(
            session,
            user_a.id,
            name="无糖乌龙咖啡蛋糕",
            category="烘焙",
            price_min=Decimal("88"),
            status="active",
            selling_points="低糖乌龙茶与咖啡风味",
        )
        await product_service.create_product(
            session,
            user_a.id,
            name="已下架隐藏款",
            category="烘焙",
            price_min=Decimal("50"),
            status="archived",
        )
        await session.commit()
        fids = [f.id for f in facts]
        pid = pool_person.id
        prod_id = prod_active.id

    async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
        return _reply(
            {
                "suggestions": [
                    {
                        "kind": "product",
                        "product_id": prod_id,
                        "label": "无糖乌龙咖啡蛋糕",
                        "reason": "基于他常喝咖啡并偏爱低糖点心",
                        "evidence_fact_ids": [fids[0], fids[1]],
                        "confidence": 0.88,
                    }
                ]
            }
        )

    monkeypatch.setattr(vision, "extract", fake_extract)

    tok_a = assistant_token.issue(user_a.id)
    tok_b = assistant_token.issue(user_b.id)

    async with new_client() as ca, new_client() as cb:
        csrf_a = await login(ca, user_a)
        await login(cb, user_b)

        # 1. 泛客池临时按需匹配（temporary=true 走无向量关键词回落）
        temp_resp = await ca.post(
            f"/api/persons/{pid}/inferred-preferences/refresh?temporary=true",
            headers=csrf_headers(csrf_a),
        )
        assert temp_resp.status_code == 200
        temp_items = temp_resp.json()["data"]
        assert len(temp_items) == 1 and temp_items[0]["label"] == "无糖乌龙咖啡蛋糕"
        assert temp_items[0]["kind"] == "product" and temp_items[0]["product_id"] == prod_id

        # 2. 助理 /api/assistant/products 只返回在售/限定，绝不暴露已下架，且 B 账号看不到
        pa = await ca.get("/api/assistant/products", headers={"X-Assistant-Token": tok_a})
        pb = await cb.get("/api/assistant/products", headers={"X-Assistant-Token": tok_b})
        assert pa.status_code == 200 and pa.json()["data"]["active_count"] == 1
        assert [it["name"] for it in pa.json()["data"]["items"]] == ["无糖乌龙咖啡蛋糕"]
        assert pb.status_code == 200 and pb.json()["data"]["active_count"] == 0
        assert pb.json()["data"]["items"] == []

        # 3. 助理 /api/assistant/persons/{id}/recommendations 正常返回且跨账号 404
        ra = await ca.get(
            f"/api/assistant/persons/{pid}/recommendations",
            headers={"X-Assistant-Token": tok_a},
        )
        rb = await cb.get(
            f"/api/assistant/persons/{pid}/recommendations",
            headers={"X-Assistant-Token": tok_b},
        )
        assert ra.status_code == 200 and len(ra.json()["data"]["items"]) == 1
        assert rb.status_code == 404

        # 4. 助理 /api/assistant/search 接受分层过滤参数
        sa = await ca.get(
            "/api/assistant/search",
            params={"q": "咖啡", "person_id": pid, "categories": ["preference"]},
            headers={"X-Assistant-Token": tok_a},
        )
        assert sa.status_code == 200
