"""Phase B：基于分簇质心 RAG 的抗干扰偏好推断引擎单测（docs/63 §3–4）。"""

import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import embedding, rag
from app.services import preference_inference as pref_service
from app.services import profile as profile_service
from app.services.vision import ModelReply, vision
from scripts.seed_catalog import seed_catalog_session
from tests.conftest import Account, rls_session


def _norm_vec(slots: dict[int, float]) -> list[float]:
    vec = [0.0] * 1024
    for idx, val in slots.items():
        vec[idx] = val
    norm = math.sqrt(sum(v * v for v in vec))
    return [v / norm for v in vec]


def _reply(parsed: dict[str, object]) -> ModelReply:
    return ModelReply(parsed=parsed, raw="{}", provider="fake", model="fake-model")


@pytest.fixture(autouse=True)
def _reset_cooldown() -> None:
    pref_service.clear_refresh_cooldowns()


@pytest.fixture
async def seeded_test_catalog(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """用 owner 连接向 keeper_test 的 catalog_chunks 写入测试用知识卡，teardown 清理。"""
    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for item in texts:
            if any(k in item for k in ("香水", "护手霜", "无火香薰", "香氛", "精油")):
                out.append(_norm_vec({0: 1.0}))
            elif any(k in item for k in ("白茶", "茶叶", "乌龙")):
                out.append(_norm_vec({10: 1.0}))
            elif "土豆" in item:
                out.append(_norm_vec({20: 1.0}))
            elif any(k in item for k in ("晚上12点睡觉", "熬夜", "晚睡")):
                out.append(_norm_vec({30: 1.0}))
            else:
                out.append(_norm_vec({40: 1.0}))
        return out

    monkeypatch.setattr(embedding, "embed", fake_embed)

    catalog_items = [
        {
            "code": "reed_diffuser",
            "label": "无火藤条香薰",
            "scene_tags": ["居家仪式感", "夜间放松"],
            "affinity_clues": "适合喜欢香水、护手霜、注重居家气味的人群",
            "budget_band": "150-480",
            "avoid_taboos": ["养猫忌精油", "对香味敏感"],
        },
        {
            "code": "hand_cream_set",
            "label": "植萃护手霜礼盒",
            "scene_tags": ["随身护理"],
            "affinity_clues": "适合喜欢护手霜和香氛护理的人群",
            "budget_band": "150-380",
            "avoid_taboos": ["皮肤过敏"],
        },
        {
            "code": "white_tea_gift",
            "label": "老白茶礼盒",
            "scene_tags": ["品茶"],
            "affinity_clues": "适合喜欢白茶、乌龙茶的人群",
            "budget_band": "200-600",
            "avoid_taboos": ["不喝茶"],
        },
    ]

    db_url = settings.database_url_migrate or settings.database_url
    assert db_url is not None
    engine = create_async_engine(db_url, pool_pre_ping=True)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as admin_session:
            await seed_catalog_session(admin_session, catalog_items, force=True)
        yield
    finally:
        async with factory() as admin_session:
            await admin_session.execute(
                text(
                    "DELETE FROM catalog_chunks "
                    "WHERE code = ANY(:codes)"
                ),
                {"codes": [item["code"] for item in catalog_items]},
            )
            await admin_session.commit()
        await engine.dispose()


def test_average_linkage_prevents_bridge_collapse() -> None:
    """Average Linkage 防止单桥句把「香水/护手霜」和「牛奶/巧克力」粘成一团。"""
    # 0=香水, 1=护手霜, 2=牛奶味护手霜(桥接句), 3=喝全脂牛奶, 4=吃巧克力
    vecs = [
        _norm_vec({0: 0.9, 1: 0.43}),  # 香水：与 1 近，与 2 疏
        _norm_vec({0: 0.72, 1: 0.69}),  # 护手霜：与 0、2 都较近
        _norm_vec({1: 0.72, 2: 0.69}),  # 牛奶味护手霜：桥接 1 和 3
        _norm_vec({2: 0.9, 3: 0.43}),  # 喝全脂牛奶：与 2、4 较近
        _norm_vec({2: 0.78, 3: 0.62}),  # 吃巧克力
    ]
    clusters = pref_service.cluster_embeddings(vecs, tau=0.63)
    # 不会塌缩成一个全包簇
    assert len(clusters) >= 2
    assert all(len(c) < len(vecs) for c in clusters)


def test_compute_weighted_centroid_favors_higher_weight() -> None:
    v1 = _norm_vec({0: 1.0})
    v2 = _norm_vec({1: 1.0})
    centroid = pref_service.compute_weighted_centroid([v1, v2], [0.9, 0.1])
    assert centroid[0] > centroid[1]
    assert math.isclose(math.sqrt(sum(x * x for x in centroid)), 1.0, rel_tol=1e-5)


async def test_cold_start_under_three_preferences_returns_empty(
    single_user: Account, seeded_test_catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有效 preference 事实 < 3 条时不调用 LLM，直接返回空。"""
    llm_called = False

    async def spy_extract(**kwargs: object) -> ModelReply:
        nonlocal llm_called
        llm_called = True
        return _reply({"suggestions": []})

    monkeypatch.setattr(vision, "extract", spy_extract)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="冷启动")
        session.add(person)
        await session.commit()
        assert person.id is not None

        for text_val in ("喜欢香水", "喜欢护手霜"):
            fact = Fact(
                user_id=single_user.id,
                person_id=person.id,
                content=text_val,
                category="preference",
                layer="attitude",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
                last_confirmed_at=datetime.now(UTC),
            )
            session.add(fact)
            await session.commit()
            await rag.index_fact(session, fact)

        res = await pref_service.refresh_inferred_preferences(session, single_user.id, person.id)

    assert res == []
    assert llm_called is False


async def test_anti_interference_pipeline_and_hard_guards(
    single_user: Account, seeded_test_catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """端到端抗干扰验证：
    1. behavior(12点睡觉) 不进偏好聚类；
    2. 孤立偏好(吃土豆, len=1)不建质心、不污染香水/护手霜质心；
    3. 过期低权重偏好(eff_weight < 0.15)被过滤；
    4. 缺 evidence_fact_ids 或引用非本簇 ID 被丢弃；
    5. 命中个人禁忌或 avoid_taboos(养猫忌精油) 被拦截；
    6. 忽略后同义词(cos>=0.85)被拦截；
    7. 结果绝不写入 facts 或 vector_chunks。
    """
    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="安姐")
        session.add(person)
        await session.flush()
        assert person.id is not None
        session.add(Relationship(user_id=single_user.id, person_id=person.id, taboo=["不吃香菜"]))

        f_perfume = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="平时喜欢香水",
            category="preference",
            layer="attitude",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f_cream = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="常用护手霜",
            category="preference",
            layer="attitude",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f_potato = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="喜欢吃土豆",
            category="preference",
            layer="attitude",
            confidence=0.8,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f_stale = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="很久以前喜欢白茶",
            category="preference",
            layer="attitude",
            weight=1.0,
            half_life_days=180,
            confidence=0.8,
            source_type="manual",
            status="confirmed",
            # 540 天 = 3 个半衰期 → 0.5^3 = 0.125 < MIN_EFF_WEIGHT(0.15)
            last_confirmed_at=datetime.now(UTC) - timedelta(days=540),
        )
        f_sleep = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="习惯晚上12点睡觉",
            category="structure",
            layer="behavior",
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f_taboo = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="家里养猫",
            category="structure",
            layer="meta",
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        f_coriander = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="禁忌香菜礼盒",
            category="taboo",
            layer="attitude",
            confidence=1.0,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        raw = RawInput(
            user_id=single_user.id,
            person_id=person.id,
            kind="text",
            raw_text="她说最近买过一款柑橘香水很喜欢",
            status="done",
        )
        session.add_all(
            [f_perfume, f_cream, f_potato, f_stale, f_sleep, f_taboo, f_coriander, raw]
        )
        await session.commit()

        for f in [f_perfume, f_cream, f_potato, f_stale, f_sleep, f_taboo, f_coriander]:
            await rag.index_fact(session, f)
        await rag.index_raw_input(session, raw)

        facts_before = (await session.execute(select(func.count(Fact.id)))).scalar_one()
        chunks_before = (await session.execute(select(func.count(VectorChunk.id)))).scalar_one()

        captured_prompts: list[str] = []

        async def fake_extract(*, prompt: str, **kwargs: object) -> ModelReply:
            captured_prompts.append(prompt)
            return _reply(
                {
                    "suggestions": [
                        # 1) 命中知识卡 avoid_taboos=("养猫忌精油") + 事实"家里养猫"，必须被拦截！
                        {
                            "label": "无火藤条香薰",
                            "reason": "基于她喜欢香水和护手霜",
                            "cluster_summary": "气味与个护偏好",
                            "evidence_fact_ids": [f_perfume.id, f_cream.id],
                            "catalog_code": "reed_diffuser",
                            "confidence": 0.91,
                        },
                        # 2) 合法可留存的建议
                        {
                            "label": "植萃护手霜礼盒",
                            "reason": "基于她平时喜欢香水和护手霜",
                            "cluster_summary": "气味与个护偏好",
                            "evidence_fact_ids": [f_perfume.id, f_cream.id],
                            "catalog_code": "hand_cream_set",
                            "confidence": 0.86,
                        },
                        # 3) 缺少 evidence_fact_ids，必须丢弃
                        {
                            "label": "无依据香薰蜡烛",
                            "reason": "猜的",
                            "evidence_fact_ids": [],
                            "confidence": 0.8,
                        },
                        # 4) 引用非本簇 ID（f_potato），必须丢弃
                        {
                            "label": "跨簇越界推荐",
                            "reason": "瞎关联土豆",
                            "evidence_fact_ids": [f_potato.id],
                            "confidence": 0.8,
                        },
                        # 5) 命中个人禁忌"香菜"，必须拦截
                        {
                            "label": "香菜风味调味礼盒",
                            "reason": "含有香菜成分",
                            "evidence_fact_ids": [f_perfume.id],
                            "confidence": 0.8,
                        },
                    ]
                }
            )

        monkeypatch.setattr(vision, "extract", fake_extract)

        # LLM 返回了 5 条里只有 1 条合法（植萃护手霜礼盒），但代码里 accepted_in_cluster<=2
        # 为了验证全部 5 条均经过拦截规则，放开单簇读取前先测一次（或验证后置保留）
        # 注意循环内 accepted_in_cluster 只在入库候选时递增，被拦截的不占用 2 条名额！
        rows = await pref_service.refresh_inferred_preferences(
            session, single_user.id, person.id
        )

        facts_after = (await session.execute(select(func.count(Fact.id)))).scalar_one()
        chunks_after = (await session.execute(select(func.count(VectorChunk.id)))).scalar_one()

    # 只触发了 1 个有效簇（香水+护手霜）；土豆孤立不建质心，白茶陈旧被过滤，12点睡觉不进偏好簇
    assert len(captured_prompts) == 1
    assert "喜欢吃土豆" not in captured_prompts[0]
    assert "柑橘香水" in captured_prompts[0]  # 原始对话语境 RAG 召回成功
    assert [r.label for r in rows] == ["植萃护手霜礼盒"]
    assert rows[0].evidence_fact_ids == [f_perfume.id, f_cream.id]
    assert facts_after == facts_before
    assert chunks_after == chunks_before

    # 测试 5 分钟冷却节流
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError) as exc_info:
            await pref_service.refresh_inferred_preferences(session, single_user.id, person.id)
        assert exc_info.value.code == ErrorCode.RATE_LIMITED

        # 忽略 "植萃护手霜礼盒" 后，再推荐同义词 "无火香氛护手霜"（cos>=0.85）应被语义防重拦截
        assert rows[0].id is not None
        dismissed = await pref_service.dismiss_preference(session, rows[0].id)
        assert dismissed.status == "dismissed"
        assert dismissed.dismissed_at is not None

        async def fake_extract_synonym(*, prompt: str, **kwargs: object) -> ModelReply:
            return _reply(
                {
                    "suggestions": [
                        {
                            "label": "高定香氛护手霜套装",
                            "reason": "基于喜欢护手霜和香水",
                            "cluster_summary": "气味与个护偏好",
                            "evidence_fact_ids": [f_perfume.id, f_cream.id],
                            "confidence": 0.85,
                        }
                    ]
                }
            )

        monkeypatch.setattr(vision, "extract", fake_extract_synonym)
        pref_service.clear_refresh_cooldowns()
        after_dismiss = await pref_service.refresh_inferred_preferences(
            session, single_user.id, person.id
        )
        assert after_dismiss == [], "忽略词的同义词（cos>=0.85）必须被语义防重拦截"

        # 验证 dismissed 历史记录完好保留，未被清空
        active = await pref_service.list_active_preferences(session, person.id)
        assert active == []
        all_rows = (
            await session.execute(
                select(InferredPreference).where(InferredPreference.person_id == person.id)
            )
        ).scalars().all()
        assert len(all_rows) == 1 and all_rows[0].status == "dismissed"


async def test_effective_weight_single_decay_matches_profile_after_refresh_weights(
    single_user: Account,
) -> None:
    """_effective_weight 与 profile.compute_weight 同源，refresh_weights 后不二次衰减。"""
    now = datetime.now(UTC)
    half_life_ago = now - timedelta(days=180)
    three_half_lives_ago = now - timedelta(days=540)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="权重校验")
        session.add(person)
        await session.flush()
        assert person.id is not None

        f_half = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="喜欢单丛",
            category="preference",
            half_life_days=180,
            weight=1.0,
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=half_life_ago,
        )
        f_stale = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="三年前喜欢喝可乐",
            category="preference",
            half_life_days=180,
            weight=1.0,
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=three_half_lives_ago,
        )
        f_manual_low = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="手工调低权重",
            category="preference",
            half_life_days=180,
            weight=0.1,
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=now,
        )
        session.add_all([f_half, f_stale, f_manual_low])
        await session.commit()

        expected_half = profile_service.compute_weight(180, half_life_ago, today=now.date())
        expected_stale = profile_service.compute_weight(
            180, three_half_lives_ago, today=now.date()
        )
        assert expected_half == pytest.approx(0.5)
        assert expected_stale == pytest.approx(0.125)

        # 每日任务跑之前：fact.weight=1.0，但有效权重已做单次衰减
        assert pref_service._effective_weight(f_half, now) == pytest.approx(expected_half)
        assert pref_service._effective_weight(f_stale, now) == pytest.approx(expected_stale)
        assert pref_service._effective_weight(f_stale, now) < pref_service.MIN_EFF_WEIGHT
        assert pref_service._effective_weight(f_manual_low, now) == pytest.approx(0.1)

        # 每日任务把衰减结果写回 fact.weight 之后：不得再叠乘第二次衰减
        updated = await profile_service.refresh_weights(session)
        assert updated >= 2
        await session.refresh(f_half)
        await session.refresh(f_stale)
        assert f_half.weight == pytest.approx(expected_half)
        assert pref_service._effective_weight(f_half, now) == pytest.approx(expected_half)
        assert pref_service._effective_weight(f_stale, now) == pytest.approx(expected_stale)


# ── v1.1.0 模块 3 纯单测（零数据库依赖）：人群加权 / 四道硬拦截 / 负反馈 / 双依据 ──


def _make_fake_product(
    pid: int,
    name: str,
    *,
    category: str = "茶",
    status: str = "active",
    price_min: float = 100.0,
    price_max: float = 200.0,
    selling_points: str = "",
    scene_tags: list[str] | None = None,
    target_audience: str = "",
    avoid_taboos: list[str] | None = None,
):
    from decimal import Decimal

    from app.models.product import Product

    return Product(
        id=pid,
        user_id=1,
        name=name,
        category=category,
        status=status,
        price_min=Decimal(str(price_min)),
        price_max=Decimal(str(price_max)),
        selling_points=selling_points,
        scene_tags=scene_tags or [],
        target_audience=target_audience,
        avoid_taboos=avoid_taboos or [],
    )


def _make_fake_fact(
    fid: int, content: str, *, category: str = "preference", status: str = "confirmed"
):
    return Fact(
        id=fid,
        user_id=1,
        person_id=1,
        content=content,
        category=category,
        confidence=0.9,
        source_type="manual",
        status=status,
        weight=1.0,
    )


def test_v110_persona_prior_and_dual_evidences_split() -> None:
    """人群标签先验加权 + 双依据清晰拆分（personal_fact_evidences vs persona_tag_evidences）。"""
    p_tea = _make_fake_product(
        1,
        "老白茶雅致礼盒",
        category="茶礼",
        selling_points="温润回甘，体面待客，无香精",
        scene_tags=["居家仪式感", "送礼"],
    )
    p_unrelated = _make_fake_product(
        2,
        "金属扳手套装",
        category="五金工具",
        selling_points="家用维修铬钒钢",
    )
    facts = [
        _make_fake_fact(10, "平时喜欢喝老白茶", status="confirmed"),
        _make_fake_fact(11, "喜欢金属扳手", status="revoked"),  # 已撤销，绝不能参与依据
    ]
    ranked, _stats = pref_service.score_and_rank_product_candidates(
        [(p_tea, 0.8), (p_unrelated, 0.9)],
        facts=facts,
        persona_tags=["公司老板娘"],
        today=datetime(2026, 5, 1, tzinfo=UTC).date(),
    )
    assert len(ranked) == 1
    hit = ranked[0]
    assert hit["id"] == 1
    assert hit["personal_fact_evidences"]
    assert hit["personal_fact_evidences"][0]["fact_id"] == 10
    assert hit["persona_tag_evidences"]
    assert hit["persona_tag_evidences"][0]["tag"] == "公司老板娘"
    # 确保 revoked 事实绝不穿透
    assert all(ev["fact_id"] != 11 for ev in hit["personal_fact_evidences"])
    assert "score_breakdown" in hit


def test_v110_four_hard_gates_zero_taboo_penetration() -> None:
    """四道硬拦截铁律：即使人群先验/向量/Rerank 分全满，禁忌/超预算/下架/防重也 0 穿透。"""
    from decimal import Decimal

    p_taboo = _make_fake_product(
        1,
        "坚果手工牛轧糖礼盒",
        category="礼盒",
        selling_points="含坚果、香甜软糯",
        avoid_taboos=["坚果过敏"],
    )
    p_cat_oil = _make_fake_product(
        2,
        "高端香薰精油礼盒",
        category="香氛",
        selling_points="含精油，居家仪式感",
    )
    p_budget = _make_fake_product(
        3,
        "奢华老白茶礼盒",
        category="茶",
        price_min=500.0,
        price_max=600.0,
        selling_points="适合企业老板待客",
    )
    p_archived = _make_fake_product(
        4,
        "已下架明前龙井",
        category="茶",
        status="archived",
        selling_points="白茶绿茶礼盒",
    )
    p_recent = _make_fake_product(
        5,
        "桂花乌龙茶礼盒",
        category="茶",
        selling_points="清香雅致茶礼",
    )
    p_dismissed = _make_fake_product(
        6,
        "陈皮白茶礼盒",
        category="茶",
        selling_points="养生润燥茶礼",
    )
    p_safe = _make_fake_product(
        7,
        "0蔗糖无坚果老白茶礼盒",
        category="茶",
        price_min=180.0,
        price_max=220.0,
        selling_points="无坚果、0蔗糖、温和白茶",
    )

    facts = [
        _make_fake_fact(20, "家里养了两只蓝猫", category="structure", status="confirmed"),
        _make_fake_fact(21, "喜欢白茶", category="preference", status="confirmed"),
    ]
    ranked, stats = pref_service.score_and_rank_product_candidates(
        [
            (p_taboo, 0.99),
            (p_cat_oil, 0.98),
            (p_budget, 0.97),
            (p_archived, 0.96),
            (p_recent, 0.95),
            (p_dismissed, 0.94),
            (p_safe, 0.72),
        ],
        facts=facts,
        persona_tags=["公司老板娘", "企业老板"],
        taboos=["坚果过敏"],
        budget_max=Decimal("200"),
        recent_ledger_notes=["去年中秋送过桂花乌龙茶礼盒"],
        dismissed_labels=["陈皮白茶礼盒"],
        rerank_scores={1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0, 5: 1.0, 6: 1.0, 7: 0.7},
        today=datetime(2026, 5, 1, tzinfo=UTC).date(),
    )
    assert [it["id"] for it in ranked] == [7]
    assert stats["blocked_taboo"] == 2
    assert stats["blocked_budget"] == 1
    assert stats["blocked_status"] == 1
    assert stats["blocked_recent"] == 1
    assert stats["blocked_dismissed"] == 1


def test_v110_fusion_config_toggles_and_negative_feedback() -> None:
    """支持切换权重/开关（供 Phase 2 横评），且簇级负反馈递进降权。"""
    p_tea = _make_fake_product(1, "老白茶礼盒", category="茶", selling_points="清香白茶")
    facts = [_make_fake_fact(30, "喜欢喝老白茶")]

    # 关闭 rerank / embedding / persona_tags 后权重动态归一化
    cfg_fact_only = pref_service.PreferenceFusionConfig(
        w_personal_fact=1.0,
        use_embedding=False,
        use_rerank=False,
        use_persona_tags=False,
    )
    ranked_base, _ = pref_service.score_and_rank_product_candidates(
        [(p_tea, 0.9)],
        facts=facts,
        persona_tags=["企业老板"],
        config=cfg_fact_only,
        today=datetime(2026, 7, 15, tzinfo=UTC).date(),
    )
    assert len(ranked_base) == 1
    assert ranked_base[0]["persona_tag_evidences"] == []
    assert ranked_base[0]["score_breakdown"]["rerank"] is None
    assert ranked_base[0]["score_breakdown"]["weights_used"] == {"personal_fact": 1.0}

    # 簇级负反馈：忽略 2 次茶类 → 评分明显低于无忽略
    ranked_penalized, _ = pref_service.score_and_rank_product_candidates(
        [(p_tea, 0.9)],
        facts=facts,
        persona_tags=["企业老板"],
        dismissed_labels=["岩茶礼盒", "普洱礼盒"],
        config=cfg_fact_only,
        today=datetime(2026, 7, 15, tzinfo=UTC).date(),
    )
    assert ranked_penalized[0]["score_breakdown"]["negative_feedback_penalty"] == 0.08
    assert ranked_penalized[0]["score"] < ranked_base[0]["score"]

