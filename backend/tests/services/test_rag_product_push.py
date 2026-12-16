"""Batch 2：统一 RAG 接通自有产品推荐（Unified RAG → Product Push）全链路单测与接口测试。

覆盖红线：
  - 仅 active / seasonal 可被 RAG 召回，pending / archived 1 秒止推
  - M4 四道硬闸门：全量禁忌 + 隐性冲突 + 安全否定词不误杀 + 预算 1.5x + 近 1 年往来与已忽略防重
  - 每条推品必带真实 evidence_fact_ids 与 product_id，绝不写 facts 或 vector_chunks
  - 双账号 RLS 交叉隔离
"""

from datetime import date, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import func, select

from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import assistant_token, conversation, rag
from app.services import product as product_service
from tests.conftest import Account, rls_session


async def _seed_person_with_profile(
    user_id: int,
    *,
    nickname: str = "王姐",
    budget_max: Decimal | None = Decimal("200"),
    taboo: list[str] | None = None,
    facts: list[tuple[str, str]] | None = None,
) -> tuple[int, list[int]]:
    async with rls_session(user_id) as session:
        person = Person(user_id=user_id, nickname=nickname, status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None
        rel = Relationship(
            user_id=user_id,
            person_id=person.id,
            circle="core",
            stage="familiar",
            gift_budget_max=budget_max,
            taboo=taboo or [],
        )
        session.add(rel)
        fact_ids: list[int] = []
        for content, category in facts or []:
            f = Fact(
                user_id=user_id,
                person_id=person.id,
                content=content,
                category=category,
                status="confirmed",
                weight=0.95,
                confidence=0.95,
                source_type="manual",
            )
            session.add(f)
            await session.flush()
            assert f.id is not None
            fact_ids.append(f.id)
        await session.commit()
        return person.id, fact_ids


async def test_unified_rag_product_push_enforces_four_gates_and_zero_pollution(
    single_user: Account,
) -> None:
    # 故意只放 2 条偏好事实（低于离线聚类冷启动门槛 3），验证实时统一 RAG 仍可安全推品
    pid, fact_ids = await _seed_person_with_profile(
        single_user.id,
        nickname="林姐",
        budget_max=Decimal("200"),
        taboo=["坚果过敏"],
        facts=[
            ("平时爱喝白茶，喜欢清淡伴手礼", "preference"),
            ("最近在严格控糖，不吃高糖甜点", "situation"),
        ],
    )

    async with rls_session(single_user.id) as session:
        # 1. 合规在售限定品（含安全否定词「0蔗糖」「无坚果」，绝不可被误杀）
        safe_tea = Product(
            user_id=single_user.id,
            name="中秋0蔗糖无坚果白茶伴手礼",
            category="茶饮礼盒",
            price_min=Decimal("188"),
            price_max=Decimal("188"),
            status="seasonal",
            selling_points="清甜回甘，0蔗糖无坚果，适合中秋送礼与控糖人群",
            scene_tags=["中秋", "伴手礼", "控糖"],
            avoid_taboos=[],
        )
        # 2. 触犯坚果过敏禁忌
        nut_box = Product(
            user_id=single_user.id,
            name="核桃仁茶点礼盒",
            category="茶饮礼盒",
            price_min=Decimal("158"),
            price_max=Decimal("158"),
            status="active",
            selling_points="精选核桃仁配白茶",
            avoid_taboos=["含坚果"],
        )
        # 3. 触犯控糖隐性禁忌
        sugar_box = Product(
            user_id=single_user.id,
            name="重糖流心白茶月饼礼盒",
            category="茶饮礼盒",
            price_min=Decimal("168"),
            price_max=Decimal("168"),
            status="active",
            selling_points="高糖浓甜白茶月饼",
            avoid_taboos=["高糖"],
        )
        # 4. 超预算 1.5x (> 300)
        expensive_tea = Product(
            user_id=single_user.id,
            name="大师典藏老白茶礼盒",
            category="茶饮礼盒",
            price_min=Decimal("398"),
            price_max=Decimal("398"),
            status="active",
            selling_points="陈年白茶伴手礼",
            avoid_taboos=[],
        )
        # 5. 近一年刚送过（防重）
        recent_tea = Product(
            user_id=single_user.id,
            name="清雅茉莉白茶罐",
            category="茶饮礼盒",
            price_min=Decimal("128"),
            price_max=Decimal("128"),
            status="active",
            selling_points="淡雅花香白茶伴手礼",
            avoid_taboos=[],
        )
        # 6. 已忽略
        dismissed_tea = Product(
            user_id=single_user.id,
            name="冷泡绿茶便携装",
            category="茶饮礼盒",
            price_min=Decimal("98"),
            price_max=Decimal("98"),
            status="active",
            selling_points="白茶绿茶混装伴手礼",
            avoid_taboos=[],
        )
        # 7. 未审核 pending + 已下架 archived
        pending_tea = Product(
            user_id=single_user.id,
            name="待审白茶礼盒",
            category="茶饮礼盒",
            price_min=Decimal("120"),
            price_max=Decimal("120"),
            status="pending",
            selling_points="白茶伴手礼",
        )
        archived_tea = Product(
            user_id=single_user.id,
            name="停售白茶礼盒",
            category="茶饮礼盒",
            price_min=Decimal("120"),
            price_max=Decimal("120"),
            status="archived",
            selling_points="白茶伴手礼",
        )
        session.add_all(
            [
                safe_tea,
                nut_box,
                sugar_box,
                expensive_tea,
                recent_tea,
                dismissed_tea,
                pending_tea,
                archived_tea,
            ]
        )
        session.add(
            Ledger(
                user_id=single_user.id,
                person_id=pid,
                direction="out",
                kind="gift",
                amount=Decimal("128"),
                occurred_at=date.today() - timedelta(days=30),
                note="中秋送了清雅茉莉白茶罐",
                status="confirmed",
            )
        )
        session.add(
            InferredPreference(
                user_id=single_user.id,
                person_id=pid,
                kind="product",
                label="冷泡绿茶便携装",
                reason="test",
                evidence_fact_ids=[fact_ids[0]],
                confidence=0.8,
                status="dismissed",
            )
        )
        await session.commit()
        safe_tea_id = int(safe_tea.id or 0)

        facts_before = int(
            (await session.execute(select(func.count()).select_from(Fact))).scalar_one()
        )
        chunks_before = int(
            (await session.execute(select(func.count()).select_from(VectorChunk))).scalar_one()
        )

        # 实时统一 RAG 推品
        res = await rag.recommend_products_for_person(session, pid, query="中秋白茶伴手礼", limit=3)
        assert res["active_product_count"] == 6
        assert len(res["items"]) == 1
        rec = res["items"][0]
        assert rec["product_id"] == safe_tea_id
        assert rec["label"] == "中秋0蔗糖无坚果白茶伴手礼"
        assert rec["is_seasonal"] is True
        assert set(rec["evidence_fact_ids"]).issubset(set(fact_ids))
        assert len(rec["evidence_fact_ids"]) >= 1
        assert res["guard_stats"]["blocked_taboo"] == 2
        assert res["guard_stats"]["blocked_budget"] == 1
        assert res["guard_stats"]["blocked_recent"] == 1
        assert res["guard_stats"]["blocked_dismissed"] == 1

        # 红线：绝不写入 facts 或 vector_chunks
        facts_after = int(
            (await session.execute(select(func.count()).select_from(Fact))).scalar_one()
        )
        chunks_after = int(
            (await session.execute(select(func.count()).select_from(VectorChunk))).scalar_one()
        )
        assert facts_after == facts_before
        assert chunks_after == chunks_before

        # 联合 rag.search(include_products=True, person_id=pid) 同样严格拦截禁忌商品
        search_hits = await rag.search(
            session, "白茶伴手礼", limit=5, person_id=pid, include_products=True
        )
        prod_hits = [h for h in search_hits if h["source_type"] == "product"]
        assert [h["source_id"] for h in prod_hits] == [safe_tea_id]

        # 1 秒止推：将唯一合规商品下架后立即消失
        await product_service.update_product(session, safe_tea_id, {"status": "archived"})
        res_after_archive = await rag.recommend_products_for_person(
            session, pid, query="中秋白茶伴手礼", limit=3
        )
        assert res_after_archive["items"] == []


async def test_assistant_realtime_rag_endpoints_and_rls(
    client: httpx.AsyncClient,
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    pid_a, _fact_ids = await _seed_person_with_profile(
        user_a.id,
        nickname="陈总",
        budget_max=Decimal("500"),
        taboo=["含酒精"],
        facts=[("喜欢精品冷萃咖啡，常在下午开会喝", "preference")],
    )
    async with rls_session(user_a.id) as session:
        session.add(
            Product(
                user_id=user_a.id,
                name="企业冷萃咖啡茶歇礼盒",
                category="企业茶歇",
                price_min=Decimal("320"),
                price_max=Decimal("320"),
                status="active",
                selling_points="手冲风味冷萃咖啡配低糖点心",
                scene_tags=["会议", "下午茶"],
            )
        )
        session.add(
            Product(
                user_id=user_a.id,
                name="朗姆酒提拉米苏礼盒",
                category="甜点",
                price_min=Decimal("220"),
                price_max=Decimal("220"),
                status="active",
                selling_points="含朗姆酒风味咖啡甜点",
                avoid_taboos=["含酒精"],
            )
        )
        await session.commit()

    headers_a = {"X-Assistant-Token": assistant_token.issue(user_a.id)}
    headers_b = {"X-Assistant-Token": assistant_token.issue(user_b.id)}

    # 1. /api/assistant/persons/{id}/recommendations?q=...&realtime=true
    rec_resp = await client.get(
        f"/api/assistant/persons/{pid_a}/recommendations",
        params={"q": "下午开会咖啡", "realtime": "true"},
        headers=headers_a,
    )
    assert rec_resp.status_code == 200
    rec_data = rec_resp.json()["data"]
    assert rec_data["mode"] == "realtime_rag"
    assert [item["label"] for item in rec_data["items"]] == ["企业冷萃咖啡茶歇礼盒"]
    assert rec_data["items"][0]["evidence_fact_ids"]
    assert rec_data["guard_stats"]["blocked_taboo"] == 1

    # 2. /api/assistant/search?include_products=true&person_id=...
    search_resp = await client.get(
        "/api/assistant/search",
        params={"q": "冷萃咖啡", "person_id": pid_a, "include_products": "true"},
        headers=headers_a,
    )
    assert search_resp.status_code == 200
    search_items = search_resp.json()["data"]["items"]
    assert any(
        it["source_type"] == "product"
        and (it.get("product_meta") or {}).get("name") == "企业冷萃咖啡茶歇礼盒"
        for it in search_items
    )
    assert all(
        (it.get("product_meta") or {}).get("name") != "朗姆酒提拉米苏礼盒"
        for it in search_items
    )

    # 3. 原生对话快照注入安全可推自有产品
    async with rls_session(user_a.id) as session:
        snap = await conversation.build_snapshot(
            session, focus_text="给陈总推荐一款下午开会喝的产品"
        )
        assert "安全可推自有产品" in snap
        assert [p["商品名"] for p in snap["安全可推自有产品"]] == ["企业冷萃咖啡茶歇礼盒"]

    # 4. 双账号 RLS 交叉隔离
    other_rec = await client.get(
        f"/api/assistant/persons/{pid_a}/recommendations",
        params={"q": "咖啡", "realtime": "true"},
        headers=headers_b,
    )
    assert other_rec.status_code == 404

    other_search = await client.get(
        "/api/assistant/search",
        params={"q": "冷萃咖啡", "include_products": "true"},
        headers=headers_b,
    )
    assert other_search.status_code == 200
    assert other_search.json()["data"]["items"] == []
