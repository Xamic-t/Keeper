"""v1.1.6 服务层单测：评测飞轮聚类、可插拔 Cross-Encoder 重排对比通道与台账追加 CLI。"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import delete

from app.db import SessionLocal, scoped_session
from app.models.eval_platform import EvalCase
from app.models.log import ExtractionLog
from app.services import data_hub, rerank
from eval_engine.schemas import ConfigSnapshot, EvalRunReport
from tests.conftest import create_user, delete_users

_SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import run_eval  # noqa: E402


def test_extract_user_edit_signals_supports_all_formats() -> None:
    signals = data_hub.extract_user_edit_signals(
        {
            "category_diffs": [
                {"from": "situation", "to": "preference"},
                {"from": "situation", "to": "preference"},
            ],
            "layer_diffs": {"behavior -> attitude": 3},
            "by_category": {
                "taboo": {"reject": 2, "rejected": 1},
                "preference": {"accept": 5, "edit": 1},
            },
            "events": [
                {
                    "action": "edit",
                    "before": {"scene_role": "none"},
                    "after": {"scene_role": "emotional_care"},
                }
            ],
        }
    )
    by_key = {(s["kind"], s["pattern_key"]): s["count"] for s in signals}
    assert by_key[("category_drift", "category:situation->preference")] == 2
    assert by_key[("layer_drift", "layer:behavior->attitude")] == 3
    assert by_key[("category_feedback", "feedback:taboo:rejected")] == 3
    assert by_key[("category_feedback", "feedback:preference:edited")] == 1
    assert by_key[("scene_role_drift", "scene_role:none->emotional_care")] == 1


@pytest.mark.asyncio
async def test_cluster_and_promote_eval_candidates_idempotent() -> None:
    user_a = create_user("flya")
    user_b = create_user("flyb")
    unique_cat = f"cat_{uuid.uuid4().hex[:6]}"
    target_cat = f"dst_{uuid.uuid4().hex[:6]}"
    created_case_ids: list[int] = []
    try:
        for uid, pver in ((user_a.id, "v7"), (user_b.id, "v8")):
            async with scoped_session(uid) as session:
                session.add(
                    ExtractionLog(
                        user_id=uid,
                        model_name="deepseek-flash",
                        prompt_version=pver,
                        user_action="edit",
                        user_edits={
                            "counts": {"edited": 2},
                            "category_diffs": [
                                {"from": unique_cat, "to": target_cat},
                                {"from": unique_cat, "to": target_cat},
                            ],
                        },
                        created_at=datetime.now(UTC),
                    )
                )
                await session.commit()

        async with SessionLocal() as raw_sess:
            res = await data_hub.cluster_eval_candidates(
                days=7, min_count=2, limit=50, raw_session=raw_sess
            )
            hit = next(
                (
                    c
                    for c in res["pending_eval_candidates"]
                    if c["pattern_key"] == f"category:{unique_cat}->{target_cat}"
                ),
                None,
            )
            assert hit is not None
            assert hit["occurrence_count"] == 4
            assert hit["affected_tenants"] == 2
            assert set(hit["prompt_versions"]) == {"v7", "v8"}
            assert hit["status"] == "pending"
            assert "user_id" not in hit

            # 首次升格创建 EvalCase
            promoted1 = await data_hub.promote_eval_candidate(
                raw_sess,
                candidate_key=hit["candidate_key"],
                pattern_key=hit["pattern_key"],
                kind=hit["kind"],
                from_value=hit["from_value"],
                to_value=hit["to_value"],
                occurrence_count=hit["occurrence_count"],
                prompt_versions=hit["prompt_versions"],
                suite="extract",
            )
            assert promoted1["promoted"] is True
            assert promoted1["created"] is True
            created_case_ids.append(promoted1["case_id"])

            # 重复升格保持幂等
            promoted2 = await data_hub.promote_eval_candidate(
                raw_sess,
                candidate_key=hit["candidate_key"],
                pattern_key=hit["pattern_key"],
                kind=hit["kind"],
                from_value=hit["from_value"],
                to_value=hit["to_value"],
                suite="extract",
            )
            assert promoted2["created"] is False
            assert promoted2["case_id"] == promoted1["case_id"]

            # 再次聚类应自动标记为 promoted
            res_after = await data_hub.cluster_eval_candidates(
                days=7, min_count=2, limit=50, raw_session=raw_sess
            )
            hit_after = next(
                c
                for c in res_after["pending_eval_candidates"]
                if c["candidate_key"] == hit["candidate_key"]
            )
            assert hit_after["status"] == "promoted"
            assert hit_after["promoted_case_id"] == promoted1["case_id"]
    finally:
        delete_users(user_a.id, user_b.id)
        if created_case_ids:
            async with SessionLocal() as clean_sess:
                await clean_sess.execute(delete(EvalCase).where(EvalCase.id.in_(created_case_ids)))
                await clean_sess.commit()


@pytest.mark.asyncio
async def test_rerank_comparison_channel_graceful_fallback_and_pluggable_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 未配置外部 endpoint/key 时不抛异常，优雅降级并回退到启发式重排
    monkeypatch.delenv("RERANK_COMPARE_BASE_URL", raising=False)
    monkeypatch.delenv("RERANK_COMPARE_API_KEY", raising=False)

    docs = [
        "高端无糖老白茶礼盒，适合送爱喝茶的长辈",
        "麻辣小龙虾零食大礼包，重辣重油",
        "福建福鼎白茶礼盒，清淡回甘",
    ]
    cmp_fallback = await rerank.compare_rerank_channels(
        "白茶 礼盒 清淡",
        docs,
        primary=rerank.RerankProviderConfig(name="unset-primary", base_url=None, api_key=None),
        candidate="compare",
        fallback_to_heuristic=True,
    )
    assert cmp_fallback["doc_count"] == 3
    assert cmp_fallback["primary"]["degraded"] is True
    assert cmp_fallback["primary"]["fallback_reason"] == "missing_endpoint_or_key"
    assert cmp_fallback["candidate"]["degraded"] is True
    assert cmp_fallback["primary"]["scores"] is not None
    assert cmp_fallback["top1_agreed"] is True

    # 可插拔自定义提供方 + 模拟 HTTP Cross-Encoder 通道对比
    class FakeCrossEncoder:
        def __init__(self, scores: list[float], name: str = "custom-ce") -> None:
            self.name = name
            self.model = "bge-reranker-custom"
            self._scores = scores

        def is_configured(self) -> bool:
            return True

        async def score(self, query: str, documents: list[str], *, top_n: int | None = None):
            del query, top_n
            return rerank.RerankResult(
                provider=self.name,
                model=self.model,
                scores=self._scores,
                ranking=sorted(range(len(documents)), key=lambda i: -self._scores[i]),
                latency_ms=12,
                degraded=False,
            )

    rerank.register_provider("test-ce", lambda _cfg: FakeCrossEncoder([0.72, 0.05, 0.94]))
    assert "test-ce" in rerank.list_providers()

    async def _fake_post_with_retry(*_args, **_kwargs) -> httpx.Response:
        req = httpx.Request("POST", "https://rerank.example.com/rerank")
        return httpx.Response(
            200,
            request=req,
            json={
                "results": [
                    {"index": 0, "relevance_score": 0.91},
                    {"index": 1, "relevance_score": 0.03},
                    {"index": 2, "relevance_score": 0.88},
                ]
            },
        )

    monkeypatch.setattr(rerank, "post_with_retry", _fake_post_with_retry)

    http_primary = rerank.RerankProviderConfig(
        name="http-primary",
        base_url="https://rerank.example.com",
        api_key="dummy-test-key",
        model="BAAI/bge-reranker-v2-m3",
    )
    cmp_live = await rerank.compare_rerank_channels(
        "白茶 礼盒 清淡",
        docs,
        primary=http_primary,
        candidate="test-ce",
    )
    assert cmp_live["primary"]["degraded"] is False
    assert cmp_live["candidate"]["degraded"] is False
    assert cmp_live["primary"]["ranking"] == [0, 2, 1]
    assert cmp_live["candidate"]["ranking"] == [2, 0, 1]
    assert cmp_live["top1_agreed"] is False
    assert cmp_live["top3_overlap"] == 1.0
    assert cmp_live["kendall_tau"] is not None


def test_run_eval_append_ledger_initializes_and_appends() -> None:
    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="keeper_ledger_"))
    try:
        ledger_file = tmp_dir / "评测记录" / "AI引擎迭代实验台账.md"
        report1 = EvalRunReport(
            suite="rag",
            dataset_name="rag_unified_golden",
            dataset_version="v1.0",
            label="rag-synthetic+rerank",
            config=ConfigSnapshot(
                suite="rag",
                prompt_version="v2",
                llm_model="rag-synthetic",
                embedding_mode="synthetic",
                rerank_enabled=True,
                rerank_model="BAAI/bge-reranker-v2-m3",
                persona_tags_enabled=True,
                git_commit="abc1234def56",
                estimated_cost_cny=0.0123,
            ),
            summary_metrics={
                "pass_at_1": 0.95,
                "pass_pow_k": 0.95,
                "taboo_violation_rate": 0.0,
                "mrr": 0.892,
                "recall_at_3": 0.96,
            },
            case_results=[],
            gate_passed=True,
        )
        count1 = run_eval.append_runs_to_ledger(
            [report1],
            ledger_path=ledger_file,
            note="baseline | v1.1.6",
            timestamp="2026-12-25 12:00",
        )
        assert count1 == 1
        content1 = ledger_file.read_text(encoding="utf-8")
        assert "# Keeper AI 引擎迭代实验台账" in content1
        assert "rag-synthetic+rerank" in content1
        assert "95.0%" in content1
        assert "0.0%" in content1
        assert "baseline \\| v1.1.6" in content1

        # 第二次追加不重复写表头
        report2 = EvalRunReport(
            suite="extraction",
            dataset_name="extraction_v7_v8_golden",
            dataset_version="v1.0",
            label="ext-v8",
            config=ConfigSnapshot(
                suite="extraction", prompt_version="v8", git_commit="abc1234def56"
            ),
            summary_metrics={"pass_at_1": 1.0, "pass_pow_k": 1.0, "taboo_violation_rate": 0.0},
            case_results=[],
            gate_passed=True,
        )
        count2 = run_eval.append_runs_to_ledger(
            [report2], ledger_path=ledger_file, timestamp="2026-12-25 12:05"
        )
        assert count2 == 1
        content2 = ledger_file.read_text(encoding="utf-8")
        assert content2.count("# Keeper AI 引擎迭代实验台账") == 1
        assert "ext-v8" in content2
        assert len([ln for ln in content2.splitlines() if ln.startswith("| 2026-12-25")]) == 2
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
