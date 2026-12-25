"""v1.1.5 回归与集成单测：BM25+RRF、查询重写、硬预过滤、增量重索引、知识库扩容、v9 抽取与记忆清洗。

规则：
  - 严禁使用 `tmp_path`（如需临时文件使用 `tempfile.mkdtemp()`）；
  - 真 Postgres + 真 pgvector + 双账号 RLS 交叉验证。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.jobs import memory_consolidation
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.person import Person
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import embedding, extract, memory_cleanup, rag
from app.services import general_knowledge as kb
from app.services.vision import ModelReply, vision
from tests.conftest import Account, rls_session


def _unit_vec(slot: int, dim: int = 1024) -> list[float]:
    vec = [0.0] * dim
    vec[slot] = 1.0
    return vec


# ── 1. Query Intent Rewrite + BM25 + RRF 纯函数与真库混合检索 ────────────


def test_rewrite_query_intent_extracts_price_bounds_negations_and_intent() -> None:
    intent1 = rag.rewrite_query_intent("帮我推荐一下200以内不要坚果无糖的白茶礼盒")
    assert intent1.intent_type == "product_recommend"
    assert intent1.price_max == Decimal("200")
    assert intent1.price_min is None
    assert "坚果" in intent1.negated_terms
    assert "控糖" in intent1.negated_terms
    assert intent1.in_stock_only is True
    assert "白茶" in intent1.rewritten_query

    intent2 = rag.rewrite_query_intent("预算200到500元商务伴手礼")
    assert intent2.price_min == Decimal("200")
    assert intent2.price_max == Decimal("500")

    intent3 = rag.rewrite_query_intent("两百以内茶礼")
    assert intent3.price_max == Decimal("200")
    assert any(s in intent3.expanded_terms for s in ("白茶", "茶叶", "茶饮"))


def test_bm25_and_rrf_fusion_boosts_dual_hit_documents() -> None:
    docs = [
        "今天天气很好，聊了些家常琐事",
        "福鼎老白茶伴手礼，清甜回甘适合商务送礼和长辈品饮",
        "普通绿茶包装盒",
    ]
    scores = rag.bm25_score_documents("福鼎老白茶伴手礼", docs)
    assert len(scores) == 3
    assert scores[1] > scores[2] > scores[0]
    assert scores[0] == 0.0

    # RRF：双路同时命中（doc 2）应高于仅单路排第 1（doc 1 / doc 3）
    rrf = rag.fuse_rrf(dense_ids=[1, 2, 4], lexical_ids=[3, 2, 5])
    assert rrf[2] > rrf[1]
    assert rrf[2] > rrf[3]


async def test_hybrid_bm25_pgvector_rrf_search_on_real_postgres(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for item in texts:
            if "白茶" in item or "茶礼" in item:
                out.append(_unit_vec(1))
            elif "威士忌" in item:
                out.append(_unit_vec(2))
            else:
                out.append(_unit_vec(3))
        return out

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(settings, "rerank_enabled", False)
    monkeypatch.setattr(embedding, "embed", _fake_embed)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="周总", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=1001,
            content="周总偏好福鼎老白茶伴手礼，讲究清甜回甘",
            person_id=person.id,
        )
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="fact",
            source_id=1002,
            content="周总偶尔小酌苏格兰单一麦芽威士忌",
            person_id=person.id,
        )
        # 写入一条尚未补齐向量的切片，验证 BM25 + RRF 纯词面补漏能力
        session.add(
            VectorChunk(
                user_id=single_user.id,
                person_id=person.id,
                scope="memory",
                content="周总特别注明老白茶不要过度包装",
                source_type="raw_input",
                source_id=2001,
                embedding=None,
            )
        )
        await session.commit()

        hits = await rag.search(session, "福鼎老白茶伴手礼", limit=3, person_id=person.id)
        assert len(hits) >= 2
        assert hits[0]["source_id"] == 1001
        assert hits[0]["rrf_score"] > 0
        assert hits[0]["bm25_score"] > 0
        # 无向量的 raw_input 也能被 BM25+RRF 召回
        assert any(h["source_id"] == 2001 for h in hits)


async def test_product_hard_prefilters_price_stock_and_zero_taboo_penetration(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", None)
    monkeypatch.setattr(settings, "rerank_enabled", False)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="林姐", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        session.add(
            Relationship(
                user_id=single_user.id,
                person_id=person.id,
                circle="core",
                stage="familiar",
                gift_budget_max=Decimal("500"),
                taboo=["坚果过敏"],
            )
        )
        session.add(
            Fact(
                user_id=single_user.id,
                person_id=person.id,
                content="家里养了两只蓝猫，非常在意宠物安全",
                category="structure",
                status="confirmed",
                weight=1.0,
                confidence=0.95,
                source_type="manual",
            )
        )
        prods = [
            Product(
                user_id=single_user.id,
                name="清雅无坚果白茶伴手礼",
                category="茶饮礼盒",
                price_min=Decimal("168"),
                price_max=Decimal("168"),
                status="active",
                selling_points="0蔗糖无坚果清淡白茶伴手礼",
                scene_tags=["伴手礼", "茶礼"],
                avoid_taboos=[],
            ),
            Product(
                user_id=single_user.id,
                name="高价典藏白茶礼盒",
                category="茶饮礼盒",
                price_min=Decimal("360"),
                price_max=Decimal("360"),
                status="active",
                selling_points="高端陈年白茶伴手礼",
                scene_tags=["伴手礼", "茶礼"],
                avoid_taboos=[],
            ),
            Product(
                user_id=single_user.id,
                name="核桃仁白茶酥礼盒",
                category="茶饮礼盒",
                price_min=Decimal("150"),
                price_max=Decimal("150"),
                status="active",
                selling_points="核桃坚果白茶伴手礼",
                scene_tags=["伴手礼"],
                avoid_taboos=["含坚果"],
            ),
            Product(
                user_id=single_user.id,
                name="已下架绝版白茶伴手礼",
                category="茶饮礼盒",
                price_min=Decimal("120"),
                price_max=Decimal("120"),
                status="archived",
                selling_points="清淡白茶伴手礼",
                scene_tags=["伴手礼"],
                avoid_taboos=[],
            ),
            Product(
                user_id=single_user.id,
                name="白茶精油香薰伴手礼",
                category="居家香氛",
                price_min=Decimal("180"),
                price_max=Decimal("180"),
                status="active",
                selling_points="植物精油白茶香薰伴手礼",
                scene_tags=["伴手礼"],
                avoid_taboos=["含精油", "养猫忌精油"],
            ),
        ]
        session.add_all(prods)
        await session.commit()

        # 自然语言查询带「200以内」：应命中 168 元安全白茶，严滤 360 元超价/下架/核桃坚果/精油香薰
        hits = await rag.search_products(
            session,
            "200以内白茶伴手礼",
            limit=5,
            person_id=person.id,
        )
        names = [h["product_meta"]["name"] for h in hits]
        assert names == ["清雅无坚果白茶伴手礼"]

        # 无 person_id 但查询自带否定约束「不要坚果」同样拦截坚果礼盒
        anon_hits = await rag.search_products(
            session,
            "200以内不要坚果的白茶伴手礼",
            limit=5,
        )
        anon_names = [h["product_meta"]["name"] for h in anon_hits]
        assert "清雅无坚果白茶伴手礼" in anon_names
        assert "核桃仁白茶酥礼盒" not in anon_names
        assert "已下架绝版白茶伴手礼" not in anon_names
        assert "高价典藏白茶礼盒" not in anon_names


# ── 2. catalog_chunks 与自有产品自动增量重索引 + 通用知识库扩容 ──────────


async def test_incremental_reindex_catalog_chunks_no_full_wipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """增量重索引只更新新增/变更卡片，绝不清空未改动条目，且最小化 embedding 调用。"""
    embed_calls: list[list[str]] = []

    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        embed_calls.append(list(texts))
        return [_unit_vec(idx % 16) for idx in range(len(texts))]

    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(embedding, "embed", _fake_embed)

    db_url = settings.database_url_migrate or settings.database_url
    engine = create_async_engine(db_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    items_v1 = [
        {
            "code": "v115_test_card_a",
            "label": "测试老白茶礼盒",
            "scene_tags": ["商务", "品茶"],
            "affinity_clues": "适合爱喝白茶客户",
            "budget_band": "200-400",
            "avoid_taboos": ["不喝茶"],
        },
        {
            "code": "v115_test_card_b",
            "label": "测试单麦威士忌",
            "scene_tags": ["答谢", "微醺"],
            "affinity_clues": "适合威士忌爱好者",
            "budget_band": "400-800",
            "avoid_taboos": ["不喝酒"],
        },
    ]
    items_v2 = [
        items_v1[0],  # 完全未变更
        {
            **items_v1[1],
            "avoid_taboos": ["不喝酒", "痛风忌酒"],  # 仅修改 meta.avoid_taboos
        },
    ]

    try:
        async with factory() as session:
            await session.execute(
                text(
                    "DELETE FROM catalog_chunks "
                    "WHERE code IN ('v115_test_card_a', 'v115_test_card_b')"
                )
            )
            await session.commit()

            # 第 1 轮：插入 2 条
            s1 = await rag.incremental_reindex_catalog_chunks(session, items=items_v1)
            assert s1["inserted"] == 2
            assert s1["updated"] == 0
            assert len(embed_calls) == 1
            assert len(embed_calls[0]) == 2

            # 第 2 轮：无变更 → 全跳过，0 次 embedding 调用
            s2 = await rag.incremental_reindex_catalog_chunks(session, items=items_v1)
            assert s2["inserted"] == 0
            assert s2["updated"] == 0
            assert s2["skipped"] == 2
            assert len(embed_calls) == 1

            # 第 3 轮：仅 1 条变更 → 仅增量更新 1 条，另 1 条跳过不重算
            s3 = await rag.incremental_reindex_catalog_chunks(session, items=items_v2)
            assert s3["inserted"] == 0
            assert s3["updated"] == 1
            assert s3["skipped"] == 1
            assert len(embed_calls) == 2
            assert len(embed_calls[1]) == 1
    finally:
        async with factory() as session:
            await session.execute(
                text(
                    "DELETE FROM catalog_chunks "
                    "WHERE code IN ('v115_test_card_a', 'v115_test_card_b')"
                )
            )
            await session.commit()
        await engine.dispose()


async def test_incremental_reindex_user_products_rls_safe(
    two_users: tuple[Account, Account],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a, user_b = two_users

    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        return [_unit_vec(5) for _ in texts]

    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(embedding, "embed", _fake_embed)

    async with rls_session(user_a.id) as s_a:
        live_a = Product(user_id=user_a.id, name="A在售茶礼", status="active", embedding=None)
        arch_a = Product(user_id=user_a.id, name="A下架茶礼", status="archived", embedding=None)
        s_a.add_all([live_a, arch_a])
        await s_a.commit()

    async with rls_session(user_b.id) as s_b:
        live_b = Product(user_id=user_b.id, name="B在售茶礼", status="active", embedding=None)
        s_b.add(live_b)
        await s_b.commit()

    async with rls_session(user_a.id) as s_a:
        stats = await rag.incremental_reindex_user_products(s_a)
        assert stats == {"scanned": 1, "reindexed": 1, "skipped": 0}
        refreshed_a = (
            await s_a.execute(select(Product).order_by(Product.id.asc()))
        ).scalars().all()
        by_name_a = {p.name: p for p in refreshed_a}
        assert by_name_a["A在售茶礼"].embedding is not None
        assert by_name_a["A下架茶礼"].embedding is None

    # 验证 user_b 的商品完全未被 user_a 的重索引触碰
    async with rls_session(user_b.id) as s_b:
        prod_b = (await s_b.execute(select(Product))).scalar_one()
        assert prod_b.embedding is None


def test_expanded_general_knowledge_covers_etiquette_spirits_and_seasonal() -> None:
    all_items = kb.search_knowledge("", limit=10)
    assert all_items["total"] == 10
    assert len(kb._KNOWLEDGE_BASE) >= 30

    q1 = kb.search_knowledge("商务宴请座次和敬酒礼仪", limit=3)
    assert q1["items"][0]["code"] == "biz_banquet_seating"

    q2 = kb.search_knowledge("威士忌洋酒单一麦芽怎么送礼", limit=3)
    assert q2["items"][0]["code"] == "spirits_whisky_brandy"

    q3 = kb.search_knowledge("痛风和高尿酸客户送礼避雷", limit=3)
    assert q3["items"][0]["code"] == "taboo_chronic_allergies"

    q4 = kb.search_knowledge("冬至立冬换季降温怎么关怀客户", limit=3)
    assert q4["items"][0]["code"] == "festival_winter_solstice_care"

    q5 = kb.search_knowledge("清酒黄酒梅子酒送礼搭配", limit=3)
    assert q5["items"][0]["code"] == "wine_sake_fruit_yellow"


# ── 3. v9_extract.md + extract.py 防护与回滚保留 ─────────────────────────


def test_v9_extract_prompt_and_v8_preserved() -> None:
    prompts_dir = Path(__file__).resolve().parents[2] / "prompts"
    assert (prompts_dir / "v8_extract.md").exists()
    assert (prompts_dir / "v9_extract.md").exists()
    assert extract.PROMPT_VERSION == "v9"

    rendered = extract.build_prompt(
        [{"id": 1, "nickname": "林姐", "aliases": [], "subject_type": "person"}],
        "text",
        reference_date=date(2026, 12, 25),
    )
    assert "2026-12-25" in rendered
    assert "不喝咖啡改喝白茶" in rendered
    assert "persona_tags" in rendered
    assert "scene_role" in rendered
    assert "ends_at" in rendered


def test_parse_result_v9_hardening() -> None:
    candidates = [
        {"id": 10, "nickname": "华盛贸易", "aliases": [], "subject_type": "company"},
    ]
    raw = {
        "person_id": 10,
        "is_chat": True,
        "facts": [
            {
                "content": "华盛贸易采买走公账开专票",
                "category": "structure",
                "layer": "attitude",  # 企业主体应自动降级为 behavior
                "tag_hint": "平时走公账",
                "half_life_days": -5,  # 非法半衰期应回退为 365
                "confidence": 0.92,
                "evidence": "每次采购都需要走公账开专票",
            },
            {
                "content": "籍贯杭州",
                "category": "permanent",
                "layer": "meta",
                "half_life_days": 30,  # permanent 强制置 None
                "confidence": 0.9,
                "evidence": "老家在杭州",
            },
            {
                "content": "伪造的偏好",
                "category": "preference",
                "layer": "attitude",
                "confidence": 0.9,
                "evidence": "原文里根本没有这句话",
            },
        ],
    }
    parsed = extract.parse_result(
        raw,
        candidates,
        source_text="华盛贸易老家在杭州，每次采购都需要走公账开专票。",
    )
    assert len(parsed.facts) == 2
    assert parsed.facts[0].layer == "behavior"
    assert parsed.facts[0].half_life_days == 365
    assert parsed.facts[0].tag_hint == "走公账"
    assert parsed.facts[1].half_life_days is None


# ── 4. memory_cleanup.py + RLS 隔离 + 定时任务 ───────────────────────────


async def test_memory_cleanup_dedup_and_decay_preserves_taboos_and_high_stakes(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "embedding_api_key", None)
    now = datetime(2026, 12, 25, 8, 0, tzinfo=UTC)
    old_90d = now - timedelta(days=90)
    old_400d = now - timedelta(days=400)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="苏姐", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        # 1) 同义冗余偏好（非高风险，由 ai_auto 写入）→ 应合并保留高分主条
        pref_main = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="平时喜欢喝清淡的福鼎白茶",
            category="preference",
            half_life_days=180,
            weight=0.95,
            confidence=0.90,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=now - timedelta(days=5),
        )
        pref_dup = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="平时喜欢喝清淡福鼎白茶！",
            category="preference",
            half_life_days=180,
            weight=0.80,
            confidence=0.96,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=now - timedelta(days=10),
        )
        # 2) 数值/年级变更事实（非重复）→ 严禁误合并
        grade_old = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="孩子目前读高二",
            category="structure",
            half_life_days=365,
            weight=0.9,
            confidence=0.9,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=now - timedelta(days=30),
        )
        grade_new = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="孩子目前读高三",
            category="structure",
            half_life_days=365,
            weight=0.95,
            confidence=0.95,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=now - timedelta(days=2),
        )
        # 3) 90 天前的短期 mood → 衰减至 <0.15 并自动软归档
        stale_mood = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="今天下雨心情有点低落",
            category="mood",
            half_life_days=14,
            weight=1.0,
            confidence=0.8,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=old_90d,
        )
        # 4) 受保护记忆：活跃禁忌 / 手工确认 / 高风险生日事实（即使 400 天前也绝不衰减、绝不删除）
        active_taboo = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="核桃坚果严重过敏",
            category="taboo",
            half_life_days=540,
            weight=1.0,
            confidence=0.99,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=old_400d,
        )
        high_stakes_birthday = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="农历二月十三生日",
            category="situation",
            half_life_days=60,
            weight=1.0,
            confidence=0.95,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=old_400d,
        )
        manual_fact = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="每次谈业务喜欢先聊旅行见闻",
            category="mood",
            half_life_days=14,
            weight=1.0,
            confidence=1.0,
            source_type="manual",
            status="confirmed",
            captured_by="manual",
            last_confirmed_at=old_400d,
        )
        session.add_all(
            [
                pref_main,
                pref_dup,
                grade_old,
                grade_new,
                stale_mood,
                active_taboo,
                high_stakes_birthday,
                manual_fact,
            ]
        )
        await session.flush()

        # 为冗余偏好、过期 mood 与活跃禁忌建立切片，检验清理只删失效切片
        for fact_obj in (pref_dup, stale_mood, active_taboo):
            assert fact_obj.id is not None
            session.add(
                VectorChunk(
                    user_id=single_user.id,
                    person_id=person.id,
                    scope="memory",
                    content=fact_obj.content,
                    source_type="fact",
                    source_id=fact_obj.id,
                )
            )
        await session.commit()

        # 先 dry_run：报告统计但不改库
        preview = await memory_cleanup.consolidate_user_memory(
            session, today=date(2026, 12, 25), dry_run=True
        )
        assert preview.duplicates_merged == 1
        assert preview.stale_archived == 1
        assert preview.protected_skipped >= 3
        await session.refresh(stale_mood)
        assert stale_mood.status == "confirmed"

        # 正式执行清洗
        report = await memory_cleanup.consolidate_user_memory(
            session, today=date(2026, 12, 25), dry_run=False
        )
        assert report.duplicates_merged == 1
        assert report.stale_archived == 1
        assert report.chunks_cleaned == 2
        assert report.protected_skipped >= 3

        for obj in (
            pref_main,
            pref_dup,
            grade_old,
            grade_new,
            stale_mood,
            active_taboo,
            high_stakes_birthday,
            manual_fact,
        ):
            await session.refresh(obj)

        # 冗余偏好软撤销，主条合并最高置信度
        assert pref_main.status == "confirmed"
        assert pref_main.confidence == pytest.approx(0.96, abs=0.001)
        assert pref_dup.status == "revoked"
        # 年级变更两条均保留
        assert grade_old.status == "confirmed"
        assert grade_new.status == "confirmed"
        # 过期低价值 mood 软归档
        assert stale_mood.status == "revoked"
        # 硬红线：禁忌、高风险生日、手工事实完好无损且 weight 保持 1.0
        assert active_taboo.status == "confirmed" and active_taboo.weight == 1.0
        assert high_stakes_birthday.status == "confirmed" and high_stakes_birthday.weight == 1.0
        assert manual_fact.status == "confirmed" and manual_fact.weight == 1.0

        # 仅保留活跃禁忌的 VectorChunk，冗余与归档切片已清除
        remaining_chunk_sids = set(
            (
                await session.execute(
                    select(VectorChunk.source_id).where(VectorChunk.source_type == "fact")
                )
            )
            .scalars()
            .all()
        )
        assert active_taboo.id in remaining_chunk_sids
        assert pref_dup.id not in remaining_chunk_sids
        assert stale_mood.id not in remaining_chunk_sids


async def test_memory_cleanup_rls_isolation_between_two_users(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    old_90d = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)

    async with rls_session(user_a.id) as s_a:
        pa = Person(user_id=user_a.id, nickname="甲客户", status="confirmed")
        s_a.add(pa)
        await s_a.flush()
        assert pa.id is not None
        fa = Fact(
            user_id=user_a.id,
            person_id=pa.id,
            content="今天加班有点累",
            category="mood",
            half_life_days=14,
            weight=1.0,
            confidence=0.8,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=old_90d,
        )
        s_a.add(fa)
        await s_a.commit()

    async with rls_session(user_b.id) as s_b:
        pb = Person(user_id=user_b.id, nickname="乙客户", status="confirmed")
        s_b.add(pb)
        await s_b.flush()
        assert pb.id is not None
        fb = Fact(
            user_id=user_b.id,
            person_id=pb.id,
            content="今天开会有点累",
            category="mood",
            half_life_days=14,
            weight=1.0,
            confidence=0.8,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
            last_confirmed_at=old_90d,
        )
        s_b.add(fb)
        await s_b.commit()
        fb_id = fb.id

    # 仅清洗 user_a
    async with rls_session(user_a.id) as s_a:
        rep_a = await memory_cleanup.consolidate_user_memory(
            s_a, today=date(2026, 12, 25), dry_run=False
        )
        assert rep_a.stale_archived == 1

    # 验证 user_b 的事实丝毫未受影响（RLS 隔离）
    async with rls_session(user_b.id) as s_b:
        fb_row = await s_b.get(Fact, fb_id)
        assert fb_row is not None
        assert fb_row.status == "confirmed"

    # 验证定时任务可跨用户安全 dry-run
    job_summary = await memory_consolidation.run_once(
        today=date(2026, 12, 25), dry_run=True
    )
    assert job_summary["users_failed"] == 0
    assert job_summary["stale_archived"] >= 1


# ── 5. v1.1.5 评审回归测试（4 P1 + 5 P2） ───────────────────────────────


async def test_p1_extract_from_raw_input_filters_hallucinated_evidence(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1: extract_from_raw_input 必须传入 source_text，生产链路拦截伪造 evidence。"""
    source_text = "林姐说最近平时爱喝福鼎老白茶，周末打算约朋友品茶。"

    async def _fake_vision_extract(  # type: ignore[no-untyped-def]
        *, prompt: str, image: bytes | None, text: str | None, schema: dict
    ):
        return ModelReply(
            parsed={
                "person_id": None,
                "is_chat": True,
                "segments": [],
                "facts": [
                    {
                        "content": "林姐平时爱喝福鼎老白茶",
                        "category": "preference",
                        "layer": "attitude",
                        "confidence": 0.92,
                        "evidence": "平时爱喝福鼎老白茶",
                    },
                    {
                        "content": "林姐喜欢去北海道滑雪",
                        "category": "preference",
                        "layer": "attitude",
                        "confidence": 0.95,
                        "evidence": "原文里根本没有的滑雪记录",
                    },
                ],
                "events": [],
                "ledgers": [],
            },
            raw="{}",
            provider="fake",
            model="fake-v9",
        )

    monkeypatch.setattr(vision, "extract", _fake_vision_extract)
    monkeypatch.setattr(settings, "rag_enabled", False)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="林姐", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None
        session.add(
            Relationship(
                user_id=single_user.id,
                person_id=person.id,
                circle="core",
                stage="familiar",
            )
        )
        raw = RawInput(
            user_id=single_user.id,
            person_id=person.id,
            kind="text",
            raw_text=source_text,
            status="pending",
        )
        session.add(raw)
        await session.commit()
        raw_id = raw.id
        person_id = person.id

    assert raw_id is not None
    res = await extract.extract_from_raw_input(
        raw_id, single_user.id, forced_person_id=person_id, skip_denoise=True
    )
    assert len(res.facts) == 1
    assert res.facts[0].content == "林姐平时爱喝福鼎老白茶"

    async with rls_session(single_user.id) as session:
        facts = list((await session.execute(select(Fact))).scalars().all())
        assert [f.content for f in facts] == ["林姐平时爱喝福鼎老白茶"]


async def test_p1_memory_cleanup_refuses_negation_flip_and_protects_cats_and_numbers(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-2 + P2-1 + P2-2: 反义否定绝不合并；单侧含数值绝不合并；隐性养猫词受保护。"""
    monkeypatch.setattr(settings, "embedding_api_key", None)
    assert (
        memory_cleanup._facts_are_semantic_duplicates(
            "喜欢喝绿茶", "不喜欢喝绿茶", None, None
        )
        is False
    )
    assert (
        memory_cleanup._facts_are_semantic_duplicates(
            "适合送白茶礼盒", "不适合送白茶礼盒", None, None
        )
        is False
    )
    assert (
        memory_cleanup._facts_are_semantic_duplicates(
            "喝茶单次预算200", "喝茶单次预算", None, None
        )
        is False
    )

    for text_val in ("家里有猫", "两只猫咪很怕香", "养了只英短", "家里有一只蓝猫", "布偶很可爱"):
        sample = Fact(
            user_id=single_user.id,
            person_id=1,
            content=text_val,
            category="structure",
            half_life_days=365,
            captured_by="ai_auto",
        )
        assert memory_cleanup.is_protected_fact(sample) is True, f"应受保护：{text_val}"

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="陈先生", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        f_pos = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="喜欢喝绿茶",
            category="preference",
            half_life_days=180,
            weight=0.9,
            confidence=0.9,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
        )
        f_neg = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="不喜欢喝绿茶",
            category="preference",
            half_life_days=180,
            weight=0.85,
            confidence=0.88,
            source_type="text",
            status="confirmed",
            captured_by="ai_auto",
        )
        session.add_all([f_pos, f_neg])
        await session.commit()

        merged, _protected, _cleaned = await memory_cleanup.deduplicate_person_facts(
            session, person.id, dry_run=False
        )
        await session.commit()
        assert merged == 0

        await session.refresh(f_pos)
        await session.refresh(f_neg)
        assert f_pos.status == "confirmed"
        assert f_neg.status == "confirmed"


async def test_p1_product_price_hard_filter_coalesce_bounds(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-3: 单价/仅上限/区间价在 SQL 与 SQLAlchemy 两路均严格遵守 COALESCE 价格硬过滤。"""
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(settings, "rerank_enabled", False)

    vec = _unit_vec(7)

    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        return [vec for _ in texts]

    monkeypatch.setattr(embedding, "embed", _fake_embed)

    async with rls_session(single_user.id) as session:
        prods = [
            Product(
                user_id=single_user.id,
                name="单价180茶礼",
                category="茶饮礼盒",
                price_min=Decimal("180"),
                price_max=None,
                status="active",
                selling_points="清香茶礼",
                embedding=vec,
            ),
            Product(
                user_id=single_user.id,
                name="仅上限500茶礼",
                category="茶饮礼盒",
                price_min=None,
                price_max=Decimal("500"),
                status="active",
                selling_points="清香茶礼",
                embedding=vec,
            ),
            Product(
                user_id=single_user.id,
                name="区间180到320茶礼",
                category="茶饮礼盒",
                price_min=Decimal("180"),
                price_max=Decimal("320"),
                status="active",
                selling_points="清香茶礼",
                embedding=vec,
            ),
            Product(
                user_id=single_user.id,
                name="单价360茶礼",
                category="茶饮礼盒",
                price_min=Decimal("360"),
                price_max=None,
                status="active",
                selling_points="清香茶礼",
                embedding=vec,
            ),
        ]
        session.add_all(prods)
        await session.commit()

        # price_max=200：仅 180 单价合规；仅上限500 与 区间180-320 必须被拦截
        under_200 = await rag.search_products(
            session, "茶礼", limit=10, price_max=Decimal("200"), query_vector=vec
        )
        names_under_200 = {h["product_meta"]["name"] for h in under_200}
        assert names_under_200 == {"单价180茶礼"}

        # price_min=300：单价180 与 区间180-320 必须被拦截；仅上限500 与 单价360 合规
        over_300 = await rag.search_products(
            session, "茶礼", limit=10, price_min=Decimal("300"), query_vector=vec
        )
        names_over_300 = {h["product_meta"]["name"] for h in over_300}
        assert names_over_300 == {"仅上限500茶礼", "单价360茶礼"}


async def test_p1_query_extracted_taboos_block_implicit_ingredients(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-4: 查询中的无糖/不要乳制品/不要海鲜/坚果过敏必须拦截隐性成分商品。"""
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", None)
    monkeypatch.setattr(settings, "rerank_enabled", False)

    i_sugar = rag.rewrite_query_intent("不要糖 0蔗糖 无糖礼盒")
    assert "控糖" in i_sugar.negated_terms
    i_dairy = rag.rewrite_query_intent("不要乳制品礼盒")
    assert "不吃乳制品" in i_dairy.negated_terms
    i_seafood = rag.rewrite_query_intent("不要海鲜礼盒")
    assert "海鲜过敏" in i_seafood.negated_terms
    i_nut = rag.rewrite_query_intent("坚果过敏伴手礼")
    assert "坚果过敏" in i_nut.negated_terms

    async with rls_session(single_user.id) as session:
        session.add_all(
            [
                Product(
                    user_id=single_user.id,
                    name="清香纯茶礼盒",
                    category="茶饮礼盒",
                    status="active",
                    selling_points="0蔗糖原叶伴手礼",
                ),
                Product(
                    user_id=single_user.id,
                    name="古法甜点伴手礼",
                    category="糕点礼盒",
                    status="active",
                    selling_points="含蔗糖全糖甜腻口感伴手礼",
                ),
                Product(
                    user_id=single_user.id,
                    name="海盐芝士曲奇伴手礼",
                    category="糕点礼盒",
                    status="active",
                    selling_points="进口芝士奶油牛奶烘焙伴手礼",
                ),
                Product(
                    user_id=single_user.id,
                    name="鲜虾脆饼伴手礼",
                    category="零食礼盒",
                    status="active",
                    selling_points="现烤鲜虾蟹味脆饼伴手礼",
                ),
                Product(
                    user_id=single_user.id,
                    name="法式核桃曲奇伴手礼",
                    category="糕点礼盒",
                    status="active",
                    selling_points="精选核桃仁杏仁伴手礼",
                ),
            ]
        )
        await session.commit()

        no_sugar = {
            h["product_meta"]["name"]
            for h in await rag.search_products(session, "不要糖的伴手礼", limit=10)
        }
        assert "古法甜点伴手礼" not in no_sugar
        assert "清香纯茶礼盒" in no_sugar

        no_dairy = {
            h["product_meta"]["name"]
            for h in await rag.search_products(session, "不要乳制品的伴手礼", limit=10)
        }
        assert "海盐芝士曲奇伴手礼" not in no_dairy

        no_seafood = {
            h["product_meta"]["name"]
            for h in await rag.search_products(session, "不要海鲜的伴手礼", limit=10)
        }
        assert "鲜虾脆饼伴手礼" not in no_seafood

        nut_allergy = {
            h["product_meta"]["name"]
            for h in await rag.search_products(session, "坚果过敏伴手礼", limit=10)
        }
        assert "法式核桃曲奇伴手礼" not in nut_allergy


async def test_p2_backfill_skip_on_empty_embed_and_dense_ids_beyond_100(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-3: backfill embedding 失败时跳过不bump updated_at；P2-4: 超过100款商品不丢老向量命中。"""
    # P2-3
    async def _empty_embed(texts: list[str]) -> list[list[float]]:
        return []

    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(embedding, "embed", _empty_embed)

    db_url = settings.database_url_migrate or settings.database_url
    engine = create_async_engine(db_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    code = "v115_p2_backfill_skip"
    item = {
        "code": code,
        "label": "回填跳过测试卡",
        "scene_tags": ["测试"],
        "affinity_clues": "测试用",
        "budget_band": "100-200",
        "avoid_taboos": [],
    }
    try:
        async with factory() as session:
            await session.execute(
                text("DELETE FROM catalog_chunks WHERE code = :code"), {"code": code}
            )
            await session.commit()
            s1 = await rag.incremental_reindex_catalog_chunks(session, items=[item])
            assert s1["inserted"] == 1
            before = (
                await session.execute(
                    text("SELECT updated_at FROM catalog_chunks WHERE code = :code"),
                    {"code": code},
                )
            ).scalar_one()

            s2 = await rag.incremental_reindex_catalog_chunks(session, items=[item])
            assert s2["backfilled"] == 0
            assert s2["skipped"] == 1
            after = (
                await session.execute(
                    text("SELECT updated_at FROM catalog_chunks WHERE code = :code"),
                    {"code": code},
                )
            ).scalar_one()
            assert after == before
    finally:
        async with factory() as session:
            await session.execute(
                text("DELETE FROM catalog_chunks WHERE code = :code"), {"code": code}
            )
            await session.commit()
        await engine.dispose()

    # P2-4
    target_vec = _unit_vec(9)
    other_vec = _unit_vec(10)
    now = datetime.now(UTC)
    async with rls_session(single_user.id) as session:
        old_target = Product(
            user_id=single_user.id,
            name="远古高匹配向量礼盒",
            category="茶饮礼盒",
            status="active",
            selling_points="稀有典藏",
            embedding=target_vec,
            updated_at=now - timedelta(days=365),
        )
        session.add(old_target)
        for idx in range(105):
            session.add(
                Product(
                    user_id=single_user.id,
                    name=f"近期常规品{idx}",
                    category="日用",
                    status="active",
                    selling_points="日常",
                    embedding=other_vec,
                    updated_at=now - timedelta(minutes=idx),
                )
            )
        await session.commit()
        scored = await rag._score_live_products(
            session, query="典藏", query_vector=target_vec, fetch_limit=5
        )
        assert any(p.name == "远古高匹配向量礼盒" for p, _ in scored)


async def test_p2_hybrid_search_bm25_not_capped_at_20(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-5: _hybrid_search 传入 limit=10 时，BM25 召回池不被 _MAX_LIMIT=20 截断。"""
    vec = _unit_vec(11)
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(settings, "rerank_enabled", False)

    seen_limits: list[int] = []
    orig_kw = rag._keyword_search

    async def _spy_kw(*args, **kwargs):  # type: ignore[no-untyped-def]
        seen_limits.append(int(args[2]))
        rows = await orig_kw(*args, **kwargs)
        assert len(rows) > 20
        return rows

    monkeypatch.setattr(rag, "_keyword_search", _spy_kw)

    async with rls_session(single_user.id) as session:
        for idx in range(26):
            session.add(
                VectorChunk(
                    user_id=single_user.id,
                    scope="memory",
                    content=f"客户偏好乌龙茶记录{idx}",
                    source_type="fact",
                    source_id=5000 + idx,
                    embedding=None,
                )
            )
        await session.commit()

        hits = await rag._hybrid_search(session, "乌龙茶", vec, limit=10)
        assert seen_limits and seen_limits[0] >= 30
        assert len(hits) == 10
