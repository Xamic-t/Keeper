"""Batch 3：RAG 精度升级、2-gram/同义词扩展、衰减加权、可选 Rerank 与离线黄金集回归。"""

from datetime import UTC, datetime

import httpx
import pytest
from pydantic import SecretStr

from app.config import settings
from app.models.fact import Fact
from app.models.person import Person
from app.services import embedding, rag, rerank
from scripts.eval_rag import run_evaluation
from tests.conftest import Account, rls_session


def test_expand_query_terms_handles_unspaced_chinese_and_synonyms() -> None:
    core, syns = rag.expand_query_terms("推荐一下戒糖早餐无坚果")
    assert "推荐" not in core
    assert "一下" not in core
    assert any(t in core for t in ("戒糖", "早餐", "坚果"))
    # 同义词扩展覆盖 0蔗糖/无糖/控糖
    assert any(s in syns for s in ("0蔗糖", "无糖", "控糖", "低糖"))

    core2, syns2 = rag.expand_query_terms("送爸妈手信")
    assert any(s in syns2 for s in ("长辈", "父母", "伴手礼", "礼盒"))


async def test_fact_decay_weight_boosts_fresher_fact_above_decayed_fact(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "embedding_api_key", None)
    monkeypatch.setattr(settings, "rerank_enabled", False)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="周姐", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        old_fact = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="以前偶尔喝白茶",
            category="preference",
            layer="attitude",
            weight=0.10,
            confidence=0.9,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        fresh_fact = Fact(
            user_id=single_user.id,
            person_id=person.id,
            content="现在特别爱喝白茶",
            category="preference",
            layer="attitude",
            weight=0.98,
            confidence=0.95,
            source_type="manual",
            status="confirmed",
            last_confirmed_at=datetime.now(UTC),
        )
        session.add_all([old_fact, fresh_fact])
        await session.commit()

        await rag.index_fact(session, old_fact)
        await rag.index_fact(session, fresh_fact)

        hits = await rag.search(session, "白茶", limit=5, person_id=person.id)
        assert len(hits) == 2
        assert hits[0]["source_id"] == fresh_fact.id
        assert hits[0]["fact_weight"] == pytest.approx(0.98, abs=0.01)
        assert hits[1]["source_id"] == old_fact.id


async def test_optional_rerank_reorders_and_gracefully_falls_back(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _same_vec(_texts: list[str]) -> list[list[float]]:
        v = [0.0] * 1024
        v[0] = 1.0
        return [v for _ in _texts]

    async def _fake_embed(texts: list[str]) -> list[list[float]]:
        return _same_vec(texts)

    class _FakeResp:
        def __init__(self, docs: list[str]) -> None:
            self._docs = docs

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "results": [
                    {
                        "index": idx,
                        "relevance_score": 0.98 if "中秋" in doc else 0.15,
                    }
                    for idx, doc in enumerate(self._docs)
                ]
            }

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "_FakeClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, *args: object, **kwargs: object) -> _FakeResp:
            payload = kwargs.get("json") or {}
            docs = list(payload.get("documents") or []) if isinstance(payload, dict) else []
            return _FakeResp(docs)

    monkeypatch.setattr(settings, "rag_enabled", True)
    monkeypatch.setattr(settings, "embedding_api_key", SecretStr("fake-key"))
    monkeypatch.setattr(settings, "rerank_enabled", True)
    monkeypatch.setattr(embedding, "embed", _fake_embed)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    async with rls_session(single_user.id) as session:
        person = Person(user_id=single_user.id, nickname="赵哥", status="confirmed")
        session.add(person)
        await session.flush()
        assert person.id is not None

        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="raw_input",
            source_id=1,
            content="聊了天气和茶叶包装",
            person_id=person.id,
        )
        await rag.index_source(
            session,
            user_id=single_user.id,
            source_type="raw_input",
            source_id=2,
            content="明确想要中秋清淡白茶伴手礼",
            person_id=person.id,
        )

        reranked = await rag.search(session, "中秋白茶伴手礼", limit=2, person_id=person.id)
        assert len(reranked) == 2
        assert reranked[0]["source_id"] == 2
        assert reranked[0]["score"] > reranked[1]["score"]

        # 模拟上游 Rerank 报错：必须静默回退，绝不抛异常
        class _FailClient(_FakeClient):
            async def post(self, *args: object, **kwargs: object) -> _FakeResp:
                raise httpx.ConnectTimeout("timeout")

        monkeypatch.setattr(httpx, "AsyncClient", _FailClient)
        assert await rerank.rerank_documents("中秋白茶", ["doc1", "doc2"]) is None
        fallback = await rag.search(session, "中秋白茶伴手礼", limit=2, person_id=person.id)
        assert len(fallback) == 2


async def test_offline_golden_eval_achieves_high_recall_and_zero_taboo_violations() -> None:
    """用离线黄金集验证：关键词与混合向量两种模式下禁忌误推率恒为 0.0% 且显著优于旧基线。"""
    kw_report = await run_evaluation(mode="keyword", compare_baseline=True)
    cur_kw = kw_report["current"]
    base_kw = kw_report["baseline"]
    assert cur_kw["taboo_violation_rate"] == 0.0
    assert cur_kw["cross_layer_noise_rate"] == 0.0
    assert cur_kw["recall_at_3"] >= 0.90
    assert cur_kw["mrr"] > base_kw["mrr"]

    hyb_report = await run_evaluation(
        mode="hybrid", synthetic_vectors=True, compare_baseline=True
    )
    cur_hyb = hyb_report["current"]
    assert cur_hyb["taboo_violation_rate"] == 0.0
    assert cur_hyb["cross_layer_noise_rate"] == 0.0
    assert cur_hyb["recall_at_3"] >= 0.92
    assert cur_hyb["mrr"] >= 0.85
