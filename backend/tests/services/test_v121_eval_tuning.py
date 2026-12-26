"""v1.2.1 Round-1 评测调优回归单测。

覆盖 #102 全部 4 项通用算法改进：
  1. RAG：expand_query_terms 安全否定剥离与领域词优先、_keyword_score 核心词恒压同义词、
     _split 短首行防重叠死移、search_products/recommend_products_for_person 画像向量融合、
     rag_suite.synthetic_embed 安全否定剥离 + 亚线性 TF + 主题解耦。
  2. Preference：_detect_themes 安全否定剥离、summary_counts 子串匹配（max_dismiss==2 -> 0.08）、
     fuse_preference_scores 簇级乘法阻尼（3 次忽略的高先验簇降到健康偏好之下）。
  3. KB 2.0：search_chunks_offline & search_knowledge RRF 归一化后再与 Rerank 融合、
     _split_section_body 短首行防重复切片风暴。
  4. Memory 2.0：临时差旅城市不误覆 residence_city、饮品子域拆分不误伤并存饮酒习惯、
     恢复词（重新开始/恢复/又开始）触发 habit_resumed。
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import settings
from app.models.fact import Fact
from app.models.knowledge_base import KnowledgeChunk
from app.models.person import Person
from app.models.product import Product
from app.services import embedding, memory_v2, product_guard, rag
from app.services import knowledge_base as kb
from app.services import preference_inference as pref
from eval_engine.suites import rag_suite

# ── 1. RAG ───────────────────────────────────────────────────────────────────


def test_keyword_score_core_hit_always_beats_synonym_only() -> None:
    terms = [f"核心词{i}" for i in range(12)]
    synonyms = ["同义词A", "同义词B", "同义词C", "同义词D"]
    score_core = rag._keyword_score("这里命中核心词0", terms, synonyms)
    score_syn_all = rag._keyword_score("同义词A 同义词B 同义词C 同义词D", terms, synonyms)
    assert score_core > 0.40
    assert score_syn_all <= 0.30
    assert score_core > score_syn_all


def test_expand_query_terms_strips_safe_negations_and_prioritizes_domain_vocab() -> None:
    core_tea, syns_tea = rag.expand_query_terms("偏爱无咖啡因花果草本茶与居家仪式感好物")
    assert all("咖啡" not in term for term in core_tea)
    assert "咖啡" not in syns_tea
    assert "拿铁" not in syns_tea
    assert "花茶" in core_tea or "草本" in core_tea

    # 超长前置干扰短语不得挤掉后面的领域核心词
    long_q = "今天天气挺不错聊了很多项目进展和生活日常顺便找一款白茶伴手礼"
    core_long, _ = rag.expand_query_terms(long_q)
    assert "白茶" in core_long
    assert "伴手礼" in core_long

    # P1-1：安全否定中的正向饮食标签（低糖/无糖/0蔗糖/零蔗糖/无坚果）精确保留，且不误扩坚果词簇
    core_diet, syns_diet = rag.expand_query_terms("低糖无坚果礼盒")
    assert "低糖" in core_diet
    assert "无坚果" in core_diet
    assert "礼盒" in core_diet
    assert any(s in syns_diet for s in ("控糖", "无糖", "0蔗糖", "零蔗糖"))
    assert all(s not in syns_diet for s in ("核桃", "花生", "杏仁", "坚果"))


def test_expand_query_terms_and_synthetic_embed_preserve_sugar_negations() -> None:
    core_zero, syns_zero = rag.expand_query_terms("0蔗糖零蔗糖无糖欧包")
    assert {"0蔗糖", "零蔗糖", "无糖", "欧包"}.issubset(set(core_zero))
    assert "控糖" in syns_zero

    sugar_idx = next(i for i, t in enumerate(rag_suite._SYNTHETIC_TOPICS) if "控糖" in t)
    nut_idx = next(i for i, t in enumerate(rag_suite._SYNTHETIC_TOPICS) if "坚果" in t)
    v_sugar = rag_suite.synthetic_embed(["0蔗糖无糖低糖全麦欧包"])[0]
    assert v_sugar[sugar_idx * 4] > 0.0

    v_nut_free = rag_suite.synthetic_embed(["低糖无坚果礼盒"])[0]
    assert v_nut_free[sugar_idx * 4] > 0.0
    assert v_nut_free[nut_idx * 4] == 0.0


def test_rag_split_avoids_duplicate_shift_after_short_leading_line() -> None:
    short_head = "标题摘要。\n"
    long_body = "。".join(f"第{i}句描述茶礼卖点与冲泡体验" for i in range(1, 80)) + "。"
    pieces = rag._split(short_head + long_body)
    assert 2 <= len(pieces) <= 8
    assert len(set(pieces)) == len(pieces)
    assert not pieces[0] == "标题摘要。"


def test_rag_suite_synthetic_embed_sublinear_tf_and_safe_negation() -> None:
    v_herbal = rag_suite.synthetic_embed(["无咖啡因温和草本花茶礼盒"])[0]
    v_coffee = rag_suite.synthetic_embed(["手冲拿铁咖啡豆"])[0]
    # coffee topic index = 3 -> slot 12
    coffee_idx = next(i for i, t in enumerate(rag_suite._SYNTHETIC_TOPICS) if "咖啡" in t)
    assert v_herbal[coffee_idx * 4] == 0.0
    assert v_coffee[coffee_idx * 4] > 0.0

    # baking 与 sugar-control 拆分为不同主题槽位
    sugar_idx = next(i for i, t in enumerate(rag_suite._SYNTHETIC_TOPICS) if "控糖" in t)
    baking_idx = next(i for i, t in enumerate(rag_suite._SYNTHETIC_TOPICS) if "欧包" in t)
    assert sugar_idx != baking_idx

    # 亚线性 TF：同主题命中 4 次的权重增长严格小于线性 4x
    v_one = rag_suite.synthetic_embed(["白茶"])[0]
    v_four = rag_suite.synthetic_embed(["白茶 茶叶 茶饮 花茶"])[0]
    tea_idx = next(i for i, t in enumerate(rag_suite._SYNTHETIC_TOPICS) if "白茶" in t)
    raw_one = 1.0 + math.log(1)
    raw_four = 1.0 + math.log(4)
    assert raw_four < 4.0 * raw_one
    assert v_four[tea_idx * 4] > 0.0 and v_one[tea_idx * 4] > 0.0


@pytest.mark.asyncio
async def test_rag_search_products_and_recommend_fuse_profile_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    person = Person(
        id=10, user_id=1, nickname="小雨", status="confirmed", created_at=now, updated_at=now
    )
    facts = [
        Fact(
            id=1,
            user_id=1,
            person_id=10,
            content="喜欢清淡烘焙与果香花茶",
            category="preference",
            status="confirmed",
            weight=0.9,
            confidence=0.9,
            source_type="manual",
            created_at=now,
        ),
        Fact(
            id=2,
            user_id=1,
            person_id=10,
            content="近期在备孕期，饮食非常注意成分干净",
            category="situation",
            status="confirmed",
            weight=0.95,
            confidence=0.95,
            source_type="manual",
            created_at=now,
        ),
    ]
    ctx = product_guard.PersonGuardContext(
        person_id=10,
        relationship=None,
        all_confirmed_facts=facts,
        taboos=[],
        confirmed_contents=[f.content for f in facts],
        budget_max=Decimal("300"),
        recent_ledger_notes=[],
        dismissed_labels=[],
    )
    prod = Product(
        id=99,
        user_id=1,
        name="桂圆红枣草本花茶礼盒",
        category="养生茶饮",
        selling_points="温和果香草本花茶",
        price_min=Decimal("128"),
        price_max=Decimal("128"),
        status="active",
        avoid_taboos=[],
    )

    captured_calls: list[dict[str, object]] = []

    async def _fake_score_live(_session, **kwargs):
        captured_calls.append(dict(kwargs))
        return [(prod, 0.88)]

    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for t in texts:
            if "果香花茶" in t:
                out.append([0.0, 1.0])
            else:
                out.append([1.0, 0.0])
        return out

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(embedding, "available", lambda: True)
    monkeypatch.setattr(embedding, "embed", _fake_embed)
    monkeypatch.setattr(product_guard, "load_person_guard_context", AsyncMock(return_value=ctx))
    monkeypatch.setattr(rag, "_score_live_products", _fake_score_live)
    monkeypatch.setattr(rag.product_service, "count_active_products", AsyncMock(return_value=1))
    monkeypatch.setattr(rag.rerank, "available", lambda: False)

    session = MagicMock()
    session.get = AsyncMock(return_value=person)
    vec_res = MagicMock()
    vec_res.all.return_value = []  # 强制触发 pref_vecs 为空时的 fallback embed 融合
    session.execute = AsyncMock(return_value=vec_res)

    await rag.search_products(session, "伴手礼", person_id=10, limit=3)
    assert len(captured_calls) == 1
    assert "果香花茶" in str(captured_calls[0]["profile_text"])
    fv = captured_calls[0]["query_vector"]
    assert isinstance(fv, list) and len(fv) == 2
    assert fv[0] > fv[1] > 0.0  # 0.6 * [1,0] + 0.4 * [0,1] 归一化

    await rag.recommend_products_for_person(session, 10, query="伴手礼", limit=3)
    assert len(captured_calls) == 2
    assert "果香花茶" in str(captured_calls[1]["profile_text"])
    rv = captured_calls[1]["query_vector"]
    assert isinstance(rv, list) and len(rv) == 2
    assert rv[0] > rv[1] > 0.0


@pytest.mark.asyncio
async def test_rag_recommend_skips_wasted_fallback_embed_when_query_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    person = Person(
        id=11, user_id=1, nickname="林姐", status="confirmed", created_at=now, updated_at=now
    )
    facts = [
        Fact(
            id=1,
            user_id=1,
            person_id=11,
            content="喜欢清雅老白茶与简约包装",
            category="preference",
            status="confirmed",
            weight=0.9,
            confidence=0.9,
            source_type="manual",
            created_at=now,
        ),
    ]
    ctx = product_guard.PersonGuardContext(
        person_id=11,
        relationship=None,
        all_confirmed_facts=facts,
        taboos=[],
        confirmed_contents=[f.content for f in facts],
        budget_max=Decimal("300"),
        recent_ledger_notes=[],
        dismissed_labels=[],
    )
    embed_calls: list[list[str]] = []

    async def _counting_embed(texts: list[str]) -> list[list[float]]:
        embed_calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(embedding, "available", lambda: True)
    monkeypatch.setattr(embedding, "embed", _counting_embed)
    monkeypatch.setattr(product_guard, "load_person_guard_context", AsyncMock(return_value=ctx))
    monkeypatch.setattr(rag, "_score_live_products", AsyncMock(return_value=[]))
    monkeypatch.setattr(rag.product_service, "count_active_products", AsyncMock(return_value=1))
    monkeypatch.setattr(rag.rerank, "available", lambda: False)

    session = MagicMock()
    session.get = AsyncMock(return_value=person)
    vec_res = MagicMock()
    vec_res.all.return_value = []
    session.execute = AsyncMock(return_value=vec_res)

    await rag.recommend_products_for_person(session, 11, query="", limit=3)
    # query 为空且首轮已生成 query_vec 时，不得再浪费 fallback_profile_texts embed
    assert len(embed_calls) == 1


# ── 2. Preference ────────────────────────────────────────────────────────────


def test_preference_detect_themes_ignores_safe_negations() -> None:
    themes = pref._detect_themes("无咖啡因草本花茶礼盒")
    assert "tea" in themes
    assert "coffee" not in themes

    # P2-1：summary_counts 子串匹配也须剥离安全否定词，不得误罚无咖啡因商品
    penalty = pref._compute_negative_feedback_penalty(
        "无咖啡因草本花茶",
        dismissed_labels=[],
        dismissed_summaries=["咖啡", "咖啡"],
    )
    assert penalty == 0.0


def test_preference_negative_feedback_summary_substring_and_cluster_dampening() -> None:
    # 保留 max_dismiss == 2 -> 0.08 契约（含 summary 子串匹配）
    penalty_2 = pref._compute_negative_feedback_penalty(
        "手工限定手办摆件",
        dismissed_labels=[],
        dismissed_summaries=["手办", "手办"],
    )
    assert penalty_2 == pytest.approx(0.08)

    # 3 次忽略的高先验咖啡簇必须被压到健康龙井茶偏好之下
    coffee = SimpleNamespace(
        id=1,
        name="精品手冲挂耳咖啡礼盒",
        category="咖啡",
        price_min=Decimal("168"),
        price_max=Decimal("168"),
        status="active",
        selling_points="单品手冲咖啡豆，适合高管与投资人",
        scene_tags=["商务", "提神"],
        target_audience="投资人",
        avoid_taboos=[],
    )
    tea = SimpleNamespace(
        id=2,
        name="明前特级龙井茶礼",
        category="茶",
        price_min=Decimal("198"),
        price_max=Decimal("198"),
        status="active",
        selling_points="清香明前龙井绿茶",
        scene_tags=["日常", "伴手礼"],
        target_audience="爱茶人士",
        avoid_taboos=[],
    )
    facts = [
        SimpleNamespace(id=1, category="preference", content="喜欢手冲咖啡", status="confirmed"),
        SimpleNamespace(id=2, category="preference", content="喜欢明前龙井茶", status="confirmed"),
    ]
    ranked, _ = pref.score_and_rank_product_candidates(
        [(coffee, 0.95), (tea, 0.65)],
        facts=facts,
        persona_tags=["投资人"],
        dismissed_labels=["精品挂耳咖啡", "冷萃美式豆", "手冲滤杯咖啡套装"],
        dismissed_summaries=["咖啡饮品"],
        today=date(2026, 4, 10),
        limit=5,
    )
    assert ranked[0]["name"] == "明前特级龙井茶礼"
    assert ranked[1]["name"] == "精品手冲挂耳咖啡礼盒"
    assert ranked[1]["score_breakdown"]["negative_feedback_penalty"] == pytest.approx(0.15)


# ── 3. KB 2.0 ────────────────────────────────────────────────────────────────


def test_kb_rrf_rerank_scale_balance() -> None:
    chunks = [
        {
            "id": 1,
            "doc_id": 1,
            "doc_title": "手册",
            "doc_status": "ready",
            "chunk_index": 0,
            "heading_path": "手册 > 白茶",
            "content": "福鼎老白茶礼盒，温和回甘适合送长辈，售价¥168。",
            "content_hash": "a1",
            "embedding": [1.0, 0.0],
        },
        {
            "id": 2,
            "doc_id": 1,
            "doc_title": "手册",
            "doc_status": "ready",
            "chunk_index": 1,
            "heading_path": "手册 > 杂项",
            "content": "包装礼袋说明，售价¥20。",
            "content_hash": "a2",
            "embedding": [0.2, 0.98],
        },
    ]
    res = kb.search_chunks_offline(
        query="福鼎老白茶",
        chunks=chunks,
        query_embedding=[1.0, 0.0],
        limit=2,
        # 若 RRF 未归一化（~0.016），id=2 会仅因 rerank 高 0.08 就翻盘；归一化后 id=1 保持第 1
        rerank_fn=lambda _q, docs: [0.55 if "老白茶" in d else 0.63 for d in docs],
    )
    assert res["reranked"] is True
    assert res["items"][0]["id"] == 1
    assert res["items"][0]["score"] > res["items"][1]["score"]
    # 0.45 * 1.0 + 0.55 * 0.55 = 0.7525
    assert res["items"][0]["score"] == pytest.approx(0.7525, abs=0.001)


@pytest.mark.asyncio
async def test_kb_search_knowledge_normalizes_rrf_before_rerank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c1 = KnowledgeChunk(
        id=1, user_id=1, doc_id=1, chunk_index=0, heading_path="手册 > 老白茶",
        content="福鼎老白茶礼盒清甜回甘，售价¥168。", content_hash="k1",
    )
    c2 = KnowledgeChunk(
        id=2, user_id=1, doc_id=1, chunk_index=1, heading_path="手册 > 礼袋",
        content="通用白茶包装礼袋说明，售价¥20。", content_hash="k2",
    )
    res_rows = MagicMock()
    res_rows.all.return_value = [(c1, "手册", "ready"), (c2, "手册", "ready")]
    session = MagicMock()
    session.execute = AsyncMock(return_value=res_rows)

    monkeypatch.setattr(kb.embedding, "available", lambda: False)
    monkeypatch.setattr(kb.rerank, "available", lambda: True)
    monkeypatch.setattr(
        kb.rerank,
        "rerank_documents",
        AsyncMock(
            side_effect=lambda _q, docs, top_n=None: [
                0.55 if "老白茶" in d else 0.56 for d in docs
            ]
        ),
    )
    out = await kb.search_knowledge(session, query="福鼎老白茶", limit=2)
    assert out["reranked"] is True
    assert out["items"][0]["id"] == 1
    assert out["items"][0]["score"] == pytest.approx(0.7525, abs=0.001)


def test_kb_split_section_body_short_leading_line_no_duplicate_storm() -> None:
    body = "简短引言。\n" + "。".join(f"第{i}条礼盒说明与保存建议" for i in range(1, 70)) + "。"
    pieces = kb._split_section_body(body, chunk_size=300, overlap=50)
    assert 2 <= len(pieces) <= 8
    assert len(set(pieces)) == len(pieces)


def test_kb_chunk_document_clamps_invalid_chunk_size_and_overlap() -> None:
    # P2-2：chunk_size <= 0 不死循环，overlap < 0 不丢字
    text_val = "一二三四五六七八九十"
    zero_chunks = kb.chunk_document(
        title="测试",
        content=text_val,
        doc_type="text",
        chunk_size=0,
        overlap=0,
    )
    assert "".join(c.content for c in zero_chunks) == text_val

    neg_overlap_chunks = kb.chunk_document(
        title="测试",
        content=text_val,
        doc_type="text",
        chunk_size=4,
        overlap=-2,
    )
    assert "".join(c.content for c in neg_overlap_chunks) == text_val


# ── 4. Memory 2.0 ────────────────────────────────────────────────────────────


def test_memory_v2_travel_city_preserves_residence_city() -> None:
    for travel_note in (
        "最近去北京出差一周",
        "周末在杭州旅游放松",
        "下周在深圳开会两天",
        "明天在南京路过顺便拜访",
        "公司在成都团建三天",
    ):
        dec = memory_v2.detect_fact_conflict(
            "住在上海静安区", "structure", travel_note, "situation"
        )
        assert dec.is_conflict is False, travel_note

    # 同一句话中先有常驻/在，后有差旅，仍正确识别居住城市
    dec_move = memory_v2.detect_fact_conflict(
        "在上海工作生活，下周去北京出差",
        "structure",
        "今年搬到杭州定居",
        "structure",
    )
    assert dec_move.is_conflict is True
    assert dec_move.slot == "residence_city"
    assert "上海->杭州" in dec_move.reason


def test_memory_v2_beverage_subdomain_shift_preserves_coexisting_wine() -> None:
    timeline = [
        {"id": 1, "content": "周末聚餐喜欢喝红酒", "category": "preference"},
        {"id": 2, "content": "平时爱喝绿茶龙井", "category": "preference"},
        {"id": 3, "content": "最近不再喝绿茶改喝白茶", "category": "preference"},
    ]
    res = memory_v2.resolve_fact_conflicts_offline(timeline)
    by_id = {f["id"]: f for f in res["all_facts"]}
    assert by_id[1]["superseded_by"] is None  # 红酒偏好必须保留
    assert by_id[2]["superseded_by"] == 3  # 绿茶被白茶替代
    assert by_id[3]["superseded_by"] is None


def test_memory_v2_resumption_markers_trigger_habit_resumed() -> None:
    for old, new in (
        ("以前戒辣不吃辣", "最近重新开始吃重辣了"),
        ("之前不喝咖啡", "工作忙恢复喝美式咖啡"),
        ("之前戒酒了", "最近应酬又开始喝酒"),
    ):
        dec = memory_v2.detect_fact_conflict(old, "preference", new, "preference")
        assert dec.is_conflict is True, (old, new)
        assert dec.reason.startswith("habit_resumed:"), dec.reason

    # P1-2：恢复词不得进入 Rule 3（explicit_shift）误伤同向强化或无关积极事实
    for old, new in (
        ("爱喝白茶", "体检恢复正常周末一起喝茶"),
        ("喜欢喝拿铁", "休假回来又开始喝拿铁"),
    ):
        dec = memory_v2.detect_fact_conflict(old, "preference", new, "preference")
        assert dec.is_conflict is False, (old, new)


def test_memory_v2_milktea_shift_does_not_hit_tea_domain() -> None:
    # P1-3：「奶茶」不得误命中 tea 域导致误覆盖白茶偏好
    assert "tea" not in memory_v2._detect_domains("最近不再喝奶茶了")
    assert "milktea" in memory_v2._detect_domains("最近不再喝奶茶了")
    dec = memory_v2.detect_fact_conflict(
        "平时喜欢喝白茶", "preference", "最近不再喝奶茶了", "preference"
    )
    assert dec.is_conflict is False
