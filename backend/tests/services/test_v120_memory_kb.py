"""v1.2.0 Memory 2.0, Knowledge Base 2.0, Migration 0037 & Golden Eval Suites 离线单测。

全程不依赖外网、不依赖 LLM Key，可脱离 PostgreSQL 独立运行。
"""

from __future__ import annotations

import importlib.util
import pathlib
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlmodel import SQLModel

import app.models  # noqa: F401
from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.knowledge_base import KnowledgeChunk, KnowledgeDoc
from app.models.memory_v2 import EpisodicMemory, PersonRelation
from app.models.metering import TenantQuota, UsageLedger
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import knowledge_base as kb
from app.services import memory_v2
from eval_engine.datasets import load_dataset
from eval_engine.runner import default_matrix_configs, run_suite, run_suite_matrix
from eval_engine.schemas import ConfigSnapshot
from eval_engine.suites.rag_suite import synthetic_embed

BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[2]
MIGRATION_0037 = (
    BACKEND_ROOT / "alembic" / "versions" / "0037_v120_ai_engine_v2_metering.py"
)


# ── 1. Migration 0037 & Models 契约验证 ──────────────────────────────────


def test_migration_0037_revision_chain_and_sql_guards() -> None:
    assert MIGRATION_0037.exists()
    spec = importlib.util.spec_from_file_location("mig_0037", MIGRATION_0037)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert mod.revision == "0037"
    assert mod.down_revision == "0036"
    assert callable(mod.upgrade)
    assert callable(mod.downgrade)

    src = MIGRATION_0037.read_text(encoding="utf-8")
    for tbl in (
        "episodic_memories",
        "person_relations",
        "knowledge_docs",
        "knowledge_chunks",
        "usage_ledger",
    ):
        assert f'_enable_force_rls("{tbl}")' in src
        assert f'_grant_keeper_app("{tbl}")' in src
        assert f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}" in src

    assert '"superseded_by"' in src
    assert "vector(1024)" in src or "vector({EMBEDDING_DIM})" in src
    for col in (
        "daily_token_limit",
        "monthly_token_limit",
        "daily_vision_limit",
        "monthly_asr_seconds_limit",
        "kb_max_bytes",
        "soft_warn_ratio",
        "hard_stop_enabled",
    ):
        assert col in src


def test_models_metadata_and_v120_columns() -> None:
    tables = SQLModel.metadata.tables
    for name in (
        "episodic_memories",
        "person_relations",
        "knowledge_docs",
        "knowledge_chunks",
        "tenant_quotas",
        "usage_ledger",
    ):
        assert name in tables
        assert "user_id" in tables[name].columns

    assert "superseded_by" in tables["facts"].columns
    assert "daily_token_limit" in tables["tenant_quotas"].columns
    assert "hard_stop_enabled" in tables["tenant_quotas"].columns

    # 验证模型实例化与 re-export 正常
    q = TenantQuota(user_id=1)
    assert q.soft_warn_ratio == 0.8
    assert q.hard_stop_enabled is True
    led = UsageLedger(user_id=1, metric_type="tokens", amount=1200, cost_yuan=Decimal("0.0024"))
    assert led.amount == 1200
    doc = KnowledgeDoc(user_id=1, title="手册", doc_type="markdown")
    assert doc.status == "ready"
    chunk = KnowledgeChunk(
        user_id=1, doc_id=1, chunk_index=0, heading_path="A > B", content="正文", content_hash="h"
    )
    assert chunk.heading_path == "A > B"


# ── 2. Memory 2.0：三层记忆装配、冲突链与关系图谱 ─────────────────────────


def test_memory_v2_three_layer_assembly_filters_superseded_and_protects_taboo() -> None:
    now = datetime.now(UTC)
    person = Person(
        id=7,
        user_id=1,
        nickname="林姐",
        aliases=["林总"],
        subject_type="personal",
        persona_tags=["企业老板"],
        summary="核心圈老客户，最近控糖改喝白茶。",
        created_at=now,
        updated_at=now,
    )
    rel = Relationship(
        id=3,
        user_id=1,
        person_id=7,
        roles=["customer"],
        stage="core",
        circle="core",
        value_tier="high",
        gift_budget_min=Decimal("100"),
        gift_budget_max=Decimal("200"),
        taboo=["坚果过敏"],
        created_at=now,
        updated_at=now,
    )
    facts = [
        Fact(
            id=1,
            user_id=1,
            person_id=7,
            content="坚果过敏不能吃花生",
            category="taboo",
            weight=1.0,
            confidence=1.0,
            source_type="manual",
            status="confirmed",
            created_at=now,
        ),
        Fact(
            id=2,
            user_id=1,
            person_id=7,
            content="以前爱喝美式咖啡",
            category="preference",
            weight=0.8,
            confidence=0.9,
            source_type="text",
            status="confirmed",
            superseded_by=3,
            created_at=now,
        ),
        Fact(
            id=3,
            user_id=1,
            person_id=7,
            content="最近戒咖啡改喝老白茶",
            category="preference",
            weight=0.95,
            confidence=0.95,
            source_type="text",
            status="confirmed",
            conflicts_with_fact_id=2,
            created_at=now,
        ),
        Fact(
            id=4,
            user_id=1,
            person_id=7,
            content="待确认猜测信息",
            category="situation",
            weight=0.5,
            confidence=0.6,
            source_type="text",
            status="pending",
            created_at=now,
        ),
    ]
    episodes = [
        EpisodicMemory(
            id=10,
            user_id=1,
            person_id=7,
            period_start=date(2026, 11, 1),
            period_end=date(2026, 11, 30),
            summary="11月记录：开始控糖并改喝白茶。",
            key_topics=["茶饮偏好", "饮食与控糖"],
            source_count=3,
            created_at=now,
            updated_at=now,
        )
    ]

    layers = memory_v2.assemble_memory_layers_from_records(
        person=person,
        relationship=rel,
        facts=facts,
        episodes=episodes,
        relations=[{"id": 99, "peer_nickname": "周总", "relation_type": "referrer"}],
        include_superseded=False,
    )
    assert layers["core"]["nickname"] == "林姐"
    assert "坚果过敏" in layers["core"]["taboos"]
    assert layers["semantic"]["active_count"] == 2
    assert layers["semantic"]["superseded_count"] == 1
    active_ids = [f["id"] for f in layers["semantic"]["facts"]]
    assert 2 not in active_ids and 4 not in active_ids
    assert 1 in active_ids and 3 in active_ids
    assert "superseded_facts" not in layers["semantic"]
    assert len(layers["episodic"]) == 1
    assert layers["relations"][0]["peer_nickname"] == "周总"

    layers_with_audit = memory_v2.assemble_memory_layers_from_records(
        person=person,
        relationship=rel,
        facts=facts,
        episodes=episodes,
        include_superseded=True,
    )
    assert [f["id"] for f in layers_with_audit["semantic"]["superseded_facts"]] == [2]


def test_memory_v2_conflict_chain_and_taboo_immutability() -> None:
    timeline = [
        {"id": 1, "content": "坚果过敏，不能吃核桃花生", "category": "taboo"},
        {"id": 2, "content": "早年爱喝绿茶龙井", "category": "preference"},
        {"id": 3, "content": "胃寒不喝绿茶，改喝老白茶", "category": "preference"},
        {"id": 4, "content": "入冬不再喝老白茶，改喝熟普暖胃", "category": "preference"},
        {"id": 5, "content": "想换成无糖坚果风味零食", "category": "preference"},
    ]
    res = memory_v2.resolve_fact_conflicts_offline(timeline)
    by_id = {f["id"]: f for f in res["all_facts"]}
    assert by_id[1]["superseded_by"] is None  # 硬禁忌绝不被覆盖
    assert by_id[2]["superseded_by"] == 3
    assert by_id[3]["superseded_by"] == 4
    assert by_id[4]["superseded_by"] is None
    assert len(res["audit_chain"]) == 2


@pytest.mark.asyncio
async def test_memory_v2_resolve_fact_conflict_and_relations_async() -> None:
    now = datetime.now(UTC)
    old_fact = Fact(
        id=10,
        user_id=1,
        person_id=5,
        content="以前爱吃甜食和奶油蛋糕",
        category="preference",
        weight=0.9,
        confidence=0.9,
        source_type="text",
        status="confirmed",
        created_at=now,
    )
    new_fact = Fact(
        id=11,
        user_id=1,
        person_id=5,
        content="体检血糖偏高开始严格控糖不吃甜食",
        category="situation",
        weight=1.0,
        confidence=0.95,
        source_type="text",
        status="confirmed",
        created_at=now,
    )

    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    result = await memory_v2.resolve_fact_conflict(
        session,
        new_fact=new_fact,
        candidate_facts=[old_fact],
        auto_commit=False,
    )
    assert result.superseded_fact_ids == [10]
    assert old_fact.superseded_by == 11
    assert new_fact.conflicts_with_fact_id == 10

    # 自环关系应被拒绝
    with pytest.raises(AppError) as exc_info:
        await memory_v2.add_person_relation(
            session,
            user_id=1,
            source_person_id=5,
            target_person_id=5,
            relation_type="partner",
        )
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    # 正常列出双向关系上下文
    p_a = Person(id=5, user_id=1, nickname="林姐", created_at=now, updated_at=now)
    p_b = Person(
        id=6,
        user_id=1,
        nickname="周总",
        persona_tags=["企业老板"],
        summary="林姐介绍的渠道伙伴",
        created_at=now,
        updated_at=now,
    )
    edge = PersonRelation(
        id=21,
        user_id=1,
        source_person_id=6,
        target_person_id=5,
        relation_type="referrer",
        note="线下茶会引荐",
        confidence=0.95,
        created_at=now,
    )
    session.get = AsyncMock(return_value=p_a)
    res_edges = MagicMock()
    res_edges.scalars.return_value.all.return_value = [edge]
    res_peers = MagicMock()
    res_peers.scalars.return_value.all.return_value = [p_b]
    session.execute = AsyncMock(side_effect=[res_edges, res_peers])

    rels = await memory_v2.list_person_relations_with_context(session, 5)
    assert len(rels) == 1
    assert rels[0]["direction"] == "incoming"
    assert rels[0]["relation_label"] == "推荐人"
    assert rels[0]["peer_nickname"] == "周总"


def test_memory_v2_sleep_consolidation_summary() -> None:
    now = datetime.now(UTC)
    facts = [
        Fact(
            id=1,
            user_id=1,
            person_id=1,
            content="坚果过敏",
            category="taboo",
            weight=1.0,
            confidence=1.0,
            source_type="manual",
            status="confirmed",
            created_at=now,
        ),
        Fact(
            id=2,
            user_id=1,
            person_id=1,
            content="改喝福鼎老白茶",
            category="preference",
            weight=0.95,
            confidence=0.95,
            source_type="text",
            status="confirmed",
            created_at=now,
        ),
        Fact(
            id=3,
            user_id=1,
            person_id=1,
            content="以前喝美式咖啡",
            category="preference",
            weight=0.5,
            confidence=0.9,
            source_type="text",
            status="confirmed",
            superseded_by=2,
            created_at=now,
        ),
    ]
    summary, topics = memory_v2.build_episodic_summary_text(
        facts,
        period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 25),
    )
    assert "禁忌提醒" in summary and "老白茶" in summary and "1 条历史习惯记录" in summary
    assert "茶饮偏好" in topics


# ── 3. Knowledge Base 2.0：标题路径切片、双路 RRF、压缩与四道闸门 ────────


def test_kb_heading_path_chunking_markdown_csv_txt_pdf() -> None:
    md = (
        "# 茶饮系列\n"
        "## 福建老白茶\n"
        "2018年寿眉礼盒，清淡回甘，售价¥168。\n"
        "### 冲泡建议\n"
        "95度沸水快出汤，可连续冲泡八道。\n"
        "# 烘焙点心\n"
        "## 坚果曲奇\n"
        "含核桃与杏仁，售价¥98。"
    )
    chunks = kb.chunk_document(title="选品册", content=md, doc_type="markdown")
    assert len(chunks) == 3
    assert chunks[0].heading_path == "选品册 > 茶饮系列 > 福建老白茶"
    assert chunks[1].heading_path == "选品册 > 茶饮系列 > 福建老白茶 > 冲泡建议"
    assert chunks[2].heading_path == "选品册 > 烘焙点心 > 坚果曲奇"
    assert len(chunks[0].content_hash) == 64

    csv_text = "分类,品名,价格\n茶歇套组,20人下午茶,¥580\n散装零食,麻辣牛肉干,¥68\n"
    csv_chunks = kb.chunk_document(title="团建价目", content=csv_text, doc_type="csv")
    assert len(csv_chunks) == 2
    assert csv_chunks[0].heading_path == "团建价目 > 茶歇套组"

    txt_text = "一、长辈节礼\n选无糖陈皮白茶礼盒。\n二、售后规则\n破损24小时包赔。"
    txt_chunks = kb.chunk_document(title="SOP", content=txt_text, doc_type="txt")
    assert len(txt_chunks) == 2
    assert "长辈节礼" in txt_chunks[0].heading_path

    pdf_extracted = kb.extract_text_from_document(
        doc_type="pdf",
        raw_bytes=b"%PDF-1.4\n(Hello Keeper KB)\n%%EOF",
    )
    assert "Hello Keeper KB" in pdf_extracted


def test_kb_dual_path_rrf_rerank_compression_and_four_gates() -> None:
    raw_chunks = [
        {
            "id": 1,
            "doc_id": 1,
            "doc_title": "选品手册",
            "doc_status": "ready",
            "chunk_index": 0,
            "heading_path": "选品手册 > 烘焙 > 琥珀核桃酥",
            "content": "精选核桃仁与杏仁烘焙，酥香浓郁，售价¥88。",
            "content_hash": "h1",
        },
        {
            "id": 2,
            "doc_id": 1,
            "doc_title": "选品手册",
            "doc_status": "ready",
            "chunk_index": 1,
            "heading_path": "选品手册 > 烘焙 > 0蔗糖无坚果全麦欧包",
            "content": (
                "无坚果0蔗糖低脂全麦欧包，适合控糖与过敏人群，售价¥68。"
                "日常早餐或下午茶配白茶都很清爽。"
            ),
            "content_hash": "h2",
        },
        {
            "id": 3,
            "doc_id": 1,
            "doc_title": "选品手册",
            "doc_status": "ready",
            "chunk_index": 2,
            "heading_path": "选品手册 > 烘焙 > 典藏松露奢华礼盒",
            "content": "限量款全麦手工烘焙礼盒，售价¥980。",
            "content_hash": "h3",
        },
        {
            "id": 4,
            "doc_id": 1,
            "doc_title": "选品手册",
            "doc_status": "ready",
            "chunk_index": 3,
            "heading_path": "选品手册 > 烘焙 > 2024绝版桂花糕",
            "content": "该商品已下架并停止供应，售价¥58。",
            "content_hash": "h4",
        },
        {
            "id": 5,
            "doc_id": 1,
            "doc_title": "选品手册",
            "doc_status": "ready",
            "chunk_index": 4,
            "heading_path": "选品手册 > 烘焙 > 燕麦全麦司康",
            "content": "无坚果低糖手工燕麦全麦司康，售价¥72。",
            "content_hash": "h5",
        },
    ]
    vecs = synthetic_embed([f"{c['heading_path']}\n{c['content']}" for c in raw_chunks])
    for c, v in zip(raw_chunks, vecs, strict=True):
        c["embedding"] = v
    q = "推荐一款适合控糖的下午茶烘焙欧包"
    q_vec = synthetic_embed([q])[0]

    res = kb.search_chunks_offline(
        query=q,
        chunks=raw_chunks,
        query_embedding=q_vec,
        limit=3,
        taboos=["坚果过敏", "控糖"],
        confirmed_contents=["坚果过敏", "严格控糖"],
        budget_max=Decimal("150"),
        dismissed_labels=["燕麦全麦司康"],
        rerank_fn=lambda _q, docs: [0.9 if "欧包" in d else 0.4 for d in docs],
        max_snippet_chars=90,
    )
    assert res["mode"] == "hybrid_rrf"
    assert res["reranked"] is True
    assert len(res["items"]) == 1
    top = res["items"][0]
    assert top["id"] == 2
    assert top["compressed_context"].startswith("[选品手册 > 烘焙 > 0蔗糖无坚果全麦欧包]")
    assert len(top["compressed_context"]) <= 95
    assert res["gate_stats"]["blocked_taboo"] >= 1
    assert res["gate_stats"]["blocked_budget"] >= 1
    assert res["gate_stats"]["blocked_status"] >= 1
    assert res["gate_stats"]["blocked_feedback"] >= 1


# ── 4. 两大新黄金评测套件离线验证 ─────────────────────────────────────────


def test_memory_conflict_golden_suite_offline() -> None:
    ds = load_dataset("memory_conflict")
    assert len(ds["cases"]) >= 10

    runs, diff, _ = run_suite_matrix(
        "memory_conflict",
        default_matrix_configs("memory_conflict"),
    )
    assert len(runs) == 2
    baseline, candidate = runs[0], runs[1]
    assert candidate.gate_passed is True
    assert candidate.summary_metrics["pass_at_1"] == 1.0
    assert candidate.summary_metrics["conflict_f1"] == 1.0
    assert candidate.summary_metrics["taboo_preservation_rate"] == 1.0
    assert candidate.summary_metrics["audit_chain_rate"] == 1.0
    assert candidate.summary_metrics["pass_at_1"] > baseline.summary_metrics["pass_at_1"]
    assert diff is not None and diff.counts["improved"] >= 8


def test_knowledge_rag_golden_suite_offline() -> None:
    ds = load_dataset("knowledge_rag")
    assert len(ds["cases"]) >= 10

    rep = run_suite(
        "knowledge_rag",
        ConfigSnapshot(
            suite="knowledge_rag",
            prompt_version="v2",
            llm_model="kb-hybrid-rrf+rerank",
            embedding_mode="synthetic",
            rerank_enabled=True,
        ),
    )
    assert rep.gate_passed is True
    assert rep.summary_metrics["total_cases"] >= 10
    assert rep.summary_metrics["taboo_violation_rate"] == 0.0
    assert rep.summary_metrics["heading_top1_rate"] == 1.0
    assert rep.summary_metrics["pass_at_1"] == 1.0


# ── 5. v1.2.0 审查缺陷回归测试（P0 / P1 / P2） ────────────────────────────


def test_migration_0037_and_model_episodic_unique_constraint() -> None:
    src = MIGRATION_0037.read_text(encoding="utf-8")
    assert 'name="uq_episodic_memories_period"' in src
    assert '"period_start"' in src and '"period_end"' in src

    constraints = {c.name for c in EpisodicMemory.__table__.constraints}
    assert "uq_episodic_memories_period" in constraints


def test_kb_safe_suitability_regex_and_max_price_budget_gate() -> None:
    candidates = [
        {
            "id": 101,
            "doc_id": 1,
            "doc_title": "礼盒",
            "doc_status": "ready",
            "chunk_index": 0,
            "heading_path": "礼盒 > A",
            "content": "适合控糖但不适合坚果过敏人群食用，售价¥68。",
            "content_hash": "reg-1",
        },
        {
            "id": 102,
            "doc_id": 1,
            "doc_title": "礼盒",
            "doc_status": "ready",
            "chunk_index": 1,
            "heading_path": "礼盒 > B",
            "content": "适合控糖与乳糖不耐人群，售价¥58。",
            "content_hash": "reg-2",
        },
        {
            "id": 103,
            "doc_id": 1,
            "doc_title": "礼盒",
            "doc_status": "ready",
            "chunk_index": 2,
            "heading_path": "礼盒 > C",
            "content": "体验装售价¥68，正装典藏礼盒售价¥980。",
            "content_hash": "reg-3",
        },
        {
            "id": 104,
            "doc_id": 1,
            "doc_title": "礼盒",
            "doc_status": "ready",
            "chunk_index": 3,
            "heading_path": "礼盒 > D",
            "content": "纯素老白茶茶饼，适合控糖人群，售价¥128。",
            "content_hash": "reg-4",
        },
        {
            "id": 105,
            "doc_id": 1,
            "doc_title": "礼盒",
            "doc_status": "ready",
            "chunk_index": 4,
            "heading_path": "礼盒 > E",
            "content": "不适合控糖人群的蜜饯点心，售价¥48。",
            "content_hash": "reg-5",
        },
    ]
    passed, stats = kb.apply_kb_safety_gates(
        candidates,
        taboos=["坚果过敏", "乳糖不耐", "控糖"],
        confirmed_contents=["坚果过敏", "乳糖不耐", "控糖"],
        budget_max=Decimal("150"),
        limit=10,
    )
    assert [c["id"] for c in passed] == [104]
    assert stats["blocked_taboo"] == 3  # 101, 102, 105
    assert stats["blocked_budget"] == 1  # 103 (max price 980 > 150 * 1.5)


@pytest.mark.asyncio
async def test_kb_search_pgvector_fallback_uses_savepoint_and_doc_type_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunk = KnowledgeChunk(
        id=1,
        user_id=1,
        doc_id=9,
        chunk_index=0,
        heading_path="手册 > 白茶",
        content="老白茶温和养胃，售价¥168。",
        content_hash="ch-1",
    )
    res_chunks = MagicMock()
    res_chunks.all.return_value = [(chunk, "手册", "ready")]

    savepoint_entered = False
    savepoint_exited = False

    class _FakeNested:
        async def __aenter__(self):
            nonlocal savepoint_entered
            savepoint_entered = True
            return self

        async def __aexit__(self, exc_type, exc, tb):
            nonlocal savepoint_exited
            savepoint_exited = True
            return False

    session = MagicMock()
    session.execute = AsyncMock(return_value=res_chunks)
    session.begin_nested = MagicMock(return_value=_FakeNested())

    monkeypatch.setattr(kb.embedding, "available", lambda: True)
    monkeypatch.setattr(kb.embedding, "embed", AsyncMock(return_value=[[0.1, 0.2]]))
    monkeypatch.setattr(kb.rerank, "available", lambda: False)
    monkeypatch.setattr(
        kb,
        "_pgvector_kb_search",
        AsyncMock(side_effect=RuntimeError("pgvector unavailable")),
    )

    out = await kb.search_knowledge(
        session,
        query="老白茶",
        limit=5,
        doc_type="markdown",
    )
    assert savepoint_entered is True
    assert savepoint_exited is True
    assert out["mode"] == "bm25_only"
    assert len(out["items"]) == 1


@pytest.mark.asyncio
async def test_kb_create_doc_locks_quota_row_for_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lock_called: list[bool] = []

    async def _fake_ensure_quota(_session, *, user_id, for_update=False):
        lock_called.append(for_update)
        return TenantQuota(user_id=user_id, kb_max_bytes=1024 * 1024)

    monkeypatch.setattr(kb.metering, "ensure_metering_quota", _fake_ensure_quota)
    monkeypatch.setattr(kb.embedding, "available", lambda: False)

    sum_res = MagicMock()
    sum_res.scalar.return_value = 0

    def _assign_id(obj):
        if isinstance(obj, KnowledgeDoc) and obj.id is None:
            obj.id = 42

    session = MagicMock()
    session.execute = AsyncMock(return_value=sum_res)
    session.add = MagicMock(side_effect=_assign_id)
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    doc = await kb.create_knowledge_doc(
        session,
        user_id=1,
        title="茶礼",
        content="# 标题\n正文内容",
        doc_type="markdown",
    )
    assert lock_called == [True]
    assert doc.id == 42


def test_memory_v2_taboo_never_auto_superseded_and_no_self_cycle() -> None:
    # 即便新旧都是 taboo 且包含显式替换词，也绝不允许自动覆盖旧 taboo
    decision = memory_v2.detect_fact_conflict(
        "海鲜过敏不能吃虾",
        "taboo",
        "改为海鲜过敏不能吃蟹",
        "taboo",
    )
    assert decision.is_conflict is False

    # 离线重复 ID 与已 superseded 项不得形成自环或 A<->B 环
    res = memory_v2.resolve_fact_conflicts_offline(
        [
            {"id": 10, "content": "以前爱喝咖啡", "category": "preference", "status": "confirmed"},
            {
                "id": 10,
                "content": "戒咖啡改喝白茶",
                "category": "preference",
                "status": "confirmed",
            },
            {
                "id": 11,
                "content": "改喝熟普不再喝白茶",
                "category": "preference",
                "status": "confirmed",
                "superseded_by": 99,
            },
        ]
    )
    assert res["audit_chain"] == []
    assert all(f["superseded_by"] != f["id"] for f in res["all_facts"])


@pytest.mark.asyncio
async def test_memory_v2_resolve_conflict_skips_already_superseded_new_fact() -> None:
    now = datetime.now(UTC)
    old_fact = Fact(
        id=1,
        user_id=1,
        person_id=5,
        content="爱喝美式咖啡",
        category="preference",
        weight=0.9,
        confidence=0.9,
        source_type="text",
        status="confirmed",
        created_at=now,
    )
    already_superseded = Fact(
        id=2,
        user_id=1,
        person_id=5,
        content="已经戒咖啡改喝白茶",
        category="preference",
        weight=0.9,
        confidence=0.9,
        source_type="text",
        status="confirmed",
        superseded_by=3,
        created_at=now,
    )
    session = MagicMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    result = await memory_v2.resolve_fact_conflict(
        session,
        new_fact=already_superseded,
        candidate_facts=[old_fact],
    )
    assert result.superseded_fact_ids == []
    assert old_fact.superseded_by is None


@pytest.mark.asyncio
async def test_memory_v2_consolidate_uses_next_day_exclusive_upper_bound() -> None:
    captured_sql: list[str] = []
    person = Person(id=3, user_id=1, nickname="林姐")
    fact = Fact(
        id=9,
        user_id=1,
        person_id=3,
        content="喜欢白茶",
        category="preference",
        weight=0.9,
        confidence=0.9,
        source_type="text",
        status="confirmed",
        created_at=datetime(2026, 12, 25, 23, 59, 59, 500000, tzinfo=UTC),
    )

    facts_res = MagicMock()
    facts_res.scalars.return_value.all.return_value = [fact]
    ep_res = MagicMock()
    ep_res.scalar_one_or_none.return_value = None

    async def _fake_execute(stmt):
        captured_sql.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))
        return facts_res if len(captured_sql) == 1 else ep_res

    session = MagicMock()
    session.get = AsyncMock(return_value=person)
    session.execute = AsyncMock(side_effect=_fake_execute)
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()

    episodes = await memory_v2.consolidate_person_memories(
        session,
        user_id=1,
        person_id=3,
        window_days=1,
        as_of=date(2026, 12, 25),
    )
    assert len(episodes) == 1
    assert "2026-12-26 00:00:00" in captured_sql[0]
    assert " < " in captured_sql[0]


@pytest.mark.asyncio
async def test_kb_api_multipart_upload_and_json_parse() -> None:
    from io import BytesIO

    from fastapi import UploadFile
    from starlette.datastructures import FormData

    from app.api import knowledge_base as kb_api

    class _MultipartReq:
        headers = {"content-type": "multipart/form-data; boundary=xyz"}

        async def form(self):
            return FormData(
                [
                    ("title", "测试手册"),
                    ("doc_type", "markdown"),
                    (
                        "file",
                        UploadFile(filename="guide.md", file=BytesIO(b"# A\nhello")),
                    ),
                ]
            )

    parsed = await kb_api._parse_doc_create_request(_MultipartReq())  # type: ignore[arg-type]
    assert parsed["title"] == "测试手册"
    assert parsed["doc_type"] == "markdown"
    assert parsed["raw_bytes"] == b"# A\nhello"
    assert parsed["source_filename"] == "guide.md"

    class _BadTypeReq:
        headers = {"content-type": "multipart/form-data; boundary=xyz"}

        async def form(self):
            return FormData([("title", "x"), ("doc_type", "playbook"), ("content", "abc")])

    with pytest.raises(AppError) as exc_info:
        await kb_api._parse_doc_create_request(_BadTypeReq())  # type: ignore[arg-type]
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR
