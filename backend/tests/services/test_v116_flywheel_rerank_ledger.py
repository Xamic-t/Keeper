"""v1.1.6 服务层单测：评测飞轮聚类、可插拔 Cross-Encoder 重排对比通道与台账追加 CLI。"""

from __future__ import annotations

import math
import pathlib
import shutil
import sys
import tempfile
import uuid
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from app.core.errors import AppError, ErrorCode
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


def test_p1_clean_enum_token_blocks_cjk_and_mixed_pii() -> None:
    assert data_hub._clean_enum_token("preference") == "preference"
    assert data_hub._clean_enum_token("emotional-care_v2") == "emotional-care_v2"
    assert data_hub._clean_enum_token("  ") == "none"
    assert data_hub._clean_enum_token("张三喜欢喝白茶") == "unknown"
    assert data_hub._clean_enum_token("张三_13800138000") == "unknown"
    assert data_hub._clean_enum_token("bad token!") == "unknown"

    signals = data_hub.extract_user_edit_signals(
        {
            "category_diffs": [{"from": "张三", "to": "李四"}],
            "by_category": {"王总_13800138000": {"reject": 3}},
        }
    )
    # 双方均退化为 unknown -> 迁移被丢弃；by_category 仅保留 unknown 键，零 PII
    assert not any(s["kind"] == "category_drift" for s in signals)
    fb = [s for s in signals if s["kind"] == "category_feedback"]
    assert fb == [
        {
            "kind": "category_feedback",
            "pattern_key": "feedback:unknown:rejected",
            "from_value": "unknown",
            "to_value": "rejected",
            "count": 3,
        }
    ]


@pytest.mark.asyncio
async def test_p1_cluster_eval_candidates_projects_only_minimal_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = create_user("flyproj")
    captured_sql: list[str] = []
    try:
        async with scoped_session(user.id) as session:
            session.add(
                ExtractionLog(
                    user_id=user.id,
                    model_name="deepseek-flash",
                    prompt_version="v8",
                    raw_output="SENSITIVE_RAW_OUTPUT_SHOULD_NOT_BE_SELECTED",
                    parsed_output={"secret": "SENSITIVE_PARSED"},
                    user_action="edit",
                    user_edits={"category_diffs": [{"from": "situation", "to": "preference"}]},
                    created_at=datetime.now(UTC),
                )
            )
            await session.commit()

        from sqlalchemy.ext.asyncio import AsyncSession as _AsyncSession

        orig_execute = _AsyncSession.execute

        async def _spy_execute(self, statement, *args, **kwargs):
            sql = str(statement)
            if "extraction_logs" in sql:
                captured_sql.append(sql)
            return await orig_execute(self, statement, *args, **kwargs)

        monkeypatch.setattr(_AsyncSession, "execute", _spy_execute)
        async with SessionLocal() as raw_sess:
            await data_hub.cluster_eval_candidates(days=7, min_count=1, raw_session=raw_sess)

        assert captured_sql
        for sql in captured_sql:
            assert "raw_output" not in sql
            assert "parsed_output" not in sql
            assert "user_edits" in sql
            assert "prompt_version" in sql
            assert "model_name" in sql
            assert "created_at" in sql
    finally:
        delete_users(user.id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://rerank.example.com",
        "http://user:pass@rerank.example.com",
        "http://127.0.0.1:8000",
        "http://127.1:8000",
        "http://localhost:8000",
        "http://169.254.169.254",
        "http://metadata.google.internal",
        "http://[::1]:8000",
        "http://[::ffff:127.0.0.1]:8000",
        "http://10.0.0.5:8080",
        "http://192.168.1.10",
    ],
)
async def test_p1_rerank_http_provider_blocks_ssrf_and_clamps_timeout(
    bad_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    async def _fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("SSRF guard failed: HTTP call should not execute")

    monkeypatch.setattr(rerank, "post_with_retry", _fail_if_called)

    cfg = rerank.RerankProviderConfig(
        name="evil",
        base_url=bad_url,
        api_key="dummy-key",
        timeout_s=999.0,
    )
    assert cfg.timeout_s == 60.0
    assert rerank.RerankProviderConfig(name="lo", timeout_s=-3.0).timeout_s == 1.0
    assert rerank.RerankProviderConfig(name="nan", timeout_s=float("nan")).timeout_s == 8.0

    prov = rerank.HttpCrossEncoderProvider(cfg)
    res = await prov.score("白茶", ["doc a", "doc b"])
    assert called is False
    assert res.degraded is True
    assert res.scores is None
    assert res.fallback_reason in (
        "invalid_scheme",
        "userinfo_not_allowed",
        "blocked_host",
        "blocked_private_ip",
    )


def test_p2_rerank_rejects_non_finite_scores_and_skips_insufficient_fallback() -> None:
    assert (
        rerank._parse_rerank_scores(
            {
                "results": [
                    {"index": 0, "relevance_score": math.inf},
                    {"index": 1, "relevance_score": math.nan},
                ]
            },
            2,
        )
        is None
    )
    mixed = rerank._parse_rerank_scores(
        {
            "results": [
                {"index": 0, "relevance_score": math.inf},
                {"index": 1, "relevance_score": 0.42},
            ]
        },
        2,
    )
    assert mixed == [0.0, 0.42]


@pytest.mark.asyncio
async def test_p2_rerank_run_with_fallback_skips_heuristic_on_insufficient_input() -> None:
    prov = rerank.HttpCrossEncoderProvider(
        rerank.RerankProviderConfig(
            name="primary",
            base_url="https://rerank.example.com",
            api_key="dummy-key",
        )
    )
    res = await rerank._run_with_fallback(
        prov,
        "白茶",
        ["only-one-doc"],
        top_n=None,
        fallback_to_heuristic=True,
    )
    assert res.degraded is True
    assert res.fallback_reason == "insufficient_input"
    assert res.scores is None


@pytest.mark.asyncio
async def test_p1_promote_eval_candidate_verifies_key_and_handles_integrity_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pattern = f"category:src_{uuid.uuid4().hex[:6]}->dst_{uuid.uuid4().hex[:6]}"
    expected_key = data_hub.build_candidate_key("category_drift", pattern)
    created_case_ids: list[int] = []
    try:
        async with SessionLocal() as raw_sess:
            # 1) 伪造不匹配的 candidate_key 必须被拒绝
            with pytest.raises(AppError) as exc_key:
                await data_hub.promote_eval_candidate(
                    raw_sess,
                    candidate_key="FLY-CAT-deadbeef00",
                    pattern_key=pattern,
                    kind="category_drift",
                    suite="extract",
                )
            assert exc_key.value.code == ErrorCode.VALIDATION_ERROR

            # 2) 自定义不匹配的 case_code 必须被拒绝
            with pytest.raises(AppError) as exc_code:
                await data_hub.promote_eval_candidate(
                    raw_sess,
                    candidate_key=expected_key,
                    pattern_key=pattern,
                    kind="category_drift",
                    suite="extract",
                    case_code="CUSTOM-WRONG-CODE",
                )
            assert exc_code.value.code == ErrorCode.VALIDATION_ERROR

            # 3) 先正常创建，再模拟并发 IntegrityError 竞争路径
            first = await data_hub.promote_eval_candidate(
                raw_sess,
                candidate_key=expected_key,
                pattern_key=pattern,
                kind="category_drift",
                from_value="situation",
                to_value="preference",
                suite="extract",
            )
            assert first["created"] is True
            created_case_ids.append(first["case_id"])

            # 模拟另一并发请求绕过首次 SELECT 后触发 EvalCase IntegrityError
            orig_flush = raw_sess.flush
            raised_once = False

            async def _race_flush(*args, **kwargs):
                nonlocal raised_once
                if not raised_once and any(isinstance(obj, EvalCase) for obj in raw_sess.new):
                    raised_once = True
                    raise IntegrityError("INSERT INTO eval_cases", {}, Exception("duplicate key"))
                return await orig_flush(*args, **kwargs)

            orig_execute = raw_sess.execute
            skipped_first_case_check = False

            async def _race_execute(statement, *args, **kwargs):
                nonlocal skipped_first_case_check
                if not skipped_first_case_check and "FROM eval_cases" in str(statement):
                    skipped_first_case_check = True

                    class _EmptyScalar:
                        def scalar_one_or_none(self):
                            return None

                    return _EmptyScalar()
                return await orig_execute(statement, *args, **kwargs)

            monkeypatch.setattr(raw_sess, "execute", _race_execute)
            monkeypatch.setattr(raw_sess, "flush", _race_flush)

            raced = await data_hub.promote_eval_candidate(
                raw_sess,
                candidate_key=expected_key,
                pattern_key=pattern,
                kind="category_drift",
                from_value="situation",
                to_value="preference",
                suite="extract",
            )
            assert raised_once is True
            assert raced["promoted"] is True
            assert raced["created"] is False
            assert raced["case_id"] == first["case_id"]
    finally:
        if created_case_ids:
            async with SessionLocal() as clean_sess:
                await clean_sess.execute(delete(EvalCase).where(EvalCase.id.in_(created_case_ids)))
                await clean_sess.commit()


def test_p2_run_eval_md_cell_cost_none_and_missing_trailing_newline() -> None:
    assert run_eval._md_cell("a\r\n`b`|c") == "a  b\\|c"
    report = EvalRunReport(
        suite="rag",
        dataset_name="ds",
        dataset_version="v1",
        label="lbl\r`x`",
        config=ConfigSnapshot(suite="rag", git_commit="abc`def", estimated_cost_cny=0.0567),
        summary_metrics={"estimated_cost_cny": None},
        case_results=[],
        gate_passed=True,
    )
    row = run_eval.format_ledger_row(report, timestamp="2026-12-25 12:00")
    assert "¥0.0567" in row
    assert "`abcdef`" in row
    assert "\r" not in row

    tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="keeper_ledger_nl_"))
    try:
        ledger_file = tmp_dir / "ledger.md"
        ledger_file.write_text("# Header\n| old | row |", encoding="utf-8")  # 无末尾换行
        run_eval.append_runs_to_ledger(
            [report], ledger_path=ledger_file, timestamp="2026-12-25 12:01"
        )
        lines = ledger_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3
        assert lines[1] == "| old | row |"
        assert lines[2].startswith("| 2026-12-25 12:01 |")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
