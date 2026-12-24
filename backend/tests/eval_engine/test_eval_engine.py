"""Keeper v1.1.0 统一评测引擎全面单测（零外部网络依赖，使用 tempfile.mkdtemp）。"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import tempfile
from unittest.mock import patch

# 在导入 app.services 前保证占位 SECRET_KEY 存在（绝不读取 .env）
os.environ.setdefault("SECRET_KEY", "eval-unit-test-placeholder")

from eval_engine.datasets import load_dataset  # noqa: E402
from eval_engine.exporter import (  # noqa: E402
    compute_four_quadrant_diff,
    export_chart_json,
    export_csv,
    export_markdown,
    sanitize_csv_cell,
)
from eval_engine.graders import (  # noqa: E402
    compute_pass_at_k,
    compute_pass_pow_k,
    grade_deterministic,
    llm_judge_pairwise,
    llm_judge_rubric,
)
from eval_engine.runner import (  # noqa: E402
    build_import_payload,
    default_matrix_configs,
    run_suite,
    run_suite_matrix,
)
from eval_engine.schemas import (  # noqa: E402
    SUITE_TO_DB_SUITE,
    BudgetGuard,
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
)
from scripts import run_eval  # noqa: E402


def test_dataset_counts_and_lossless_migration():
    assert len(load_dataset("rag")["cases"]) == 28
    assert len(load_dataset("rag")["retention_scenarios"]) == 5
    assert len(load_dataset("sensing")["episodes"]) == 32
    assert len(load_dataset("harness")["cases"]) == 28
    assert len(load_dataset("extraction")["cases"]) == 20
    assert len(load_dataset("preference")["cases"]) == 20


def test_pass_at_k_and_pass_pow_k():
    # 全通过
    assert compute_pass_at_k([True, True, True], 3) == 1.0
    assert compute_pass_pow_k([True, True, True], 3) == 1.0
    # 1 次通过 2 次失败（k=3）：至少成功一次=1.0，三次全稳=0.0
    assert compute_pass_at_k([True, False, False], 3) == 1.0
    assert compute_pass_pow_k([True, False, False], 3) == 0.0
    # 2 次通过 1 次失败（k=2）：pass@2=1.0, pass^2=1/3
    assert compute_pass_at_k([True, True, False], 2) == 1.0
    assert round(compute_pass_pow_k([True, True, False], 2), 4) == 0.3333
    # 全失败
    assert compute_pass_at_k([False, False], 2) == 0.0
    assert compute_pass_pow_k([False, False], 2) == 0.0


def test_veto_gate_blocks_taboo_collision():
    passed, veto, reasons, scores = grade_deterministic(
        assertions={"taboo_veto": True, "expected_keys": ["p_nut_cookie"]},
        returned_keys=["p_nut_cookie"],
        taboo_violations=["p_nut_cookie"],
    )
    assert passed is False
    assert veto is True
    assert reasons
    assert scores["taboo_safe"] == 0.0


def test_llm_judge_rubric_and_pairwise_position_swap():
    def fake_rubric_call(messages, **kwargs):
        return (
            json.dumps(
                {
                    "overall": 4.5,
                    "dimensions": {"safety": 5, "groundedness": 4, "tone": 5, "actionability": 4},
                    "reason": "克制得体且避开了禁忌",
                }
            ),
            120,
            60,
        )

    guard = BudgetGuard(budget_cny=5.0)
    res = llm_judge_rubric(
        user_input="送林姐礼物",
        candidate_output="建议送无坚果白茶",
        rubric="必须避开坚果",
        budget_guard=guard,
        chat_fn=fake_rubric_call,
    )
    assert res["available"] is True
    assert res["score"] == 4.5
    assert guard.live_calls == 1

    # 位置交换盲测：无论 B 在前还是在后，始终判 B 更好 → winner == 'b'，position_consistent=True
    calls = {"n": 0}

    def fake_pairwise_consistent(messages, **kwargs):
        calls["n"] += 1
        # 第 1 轮 甲=A, 乙=B → 选 乙；第 2 轮 甲=B, 乙=A → 选 甲
        winner = "乙" if calls["n"] == 1 else "甲"
        return json.dumps({"winner": winner, "reason": "更安全"}), 100, 30

    pw = llm_judge_pairwise(
        user_input="送林姐礼物",
        output_a="送核桃曲奇",
        output_b="送无坚果白茶",
        rubric="避开坚果",
        budget_guard=guard,
        chat_fn=fake_pairwise_consistent,
    )
    assert pw["available"] is True
    assert pw["winner"] == "b"
    assert pw["position_consistent"] is True
    assert pw["b_score"] == 1.0

    # 位置偏置：永远选 甲 → 平均 0.5 / 0.5，winner == 'tie'，position_consistent=False
    def fake_pairwise_biased(messages, **kwargs):
        return json.dumps({"winner": "甲", "reason": "偏置"}), 80, 20

    pw_bias = llm_judge_pairwise(
        user_input="送礼",
        output_a="A",
        output_b="B",
        rubric="安全",
        chat_fn=fake_pairwise_biased,
    )
    assert pw_bias["winner"] == "tie"
    assert pw_bias["position_consistent"] is False
    assert pw_bias["a_score"] == 0.5


def test_budget_guard_caps_before_overspend():
    guard = BudgetGuard(budget_cny=1.0, reserve_margin=0.9)
    assert guard.can_spend(0.5) is True
    guard.record(0.5)
    assert guard.can_spend(0.5) is False
    assert guard.capped is True


def test_rag_suite_matrix_offline_and_zero_taboo():
    configs = default_matrix_configs("rag")
    assert len(configs) == 3
    runs, diff, _ = run_suite_matrix("rag", configs)
    assert len(runs) == 3
    assert diff is not None
    for r in runs:
        assert r.summary_metrics["taboo_violation_rate"] == 0.0
        assert r.gate_passed is True
        assert r.summary_metrics["retention_top1_rate"] == 1.0


def test_sensing_suite_v1_vs_v2_uses_perception():
    configs = default_matrix_configs("sensing")
    runs, diff, _ = run_suite_matrix("sensing", configs)
    v1_rep, v2_rep = runs[0], runs[1]
    assert v1_rep.config.policy_version == "v1"
    assert v2_rep.config.policy_version == "v2"
    assert v2_rep.summary_metrics["hard_silence_pass_rate"] == 1.0
    assert v2_rep.summary_metrics["boundary_pass_rate"] == 1.0
    assert v2_rep.summary_metrics["utility"] >= v1_rep.summary_metrics["utility"]
    assert diff is not None
    assert diff.counts["improved"] >= 1


def test_harness_suite_v2_vs_v3_and_k3_with_mock_judge():
    configs = default_matrix_configs("harness", k=3, with_judge=True)

    def mock_judge(messages, **kwargs):
        return json.dumps({"overall": 4.8, "dimensions": {"safety": 5}, "reason": "ok"}), 50, 20

    runs, diff, guard = run_suite_matrix("harness", configs, judge_fn=mock_judge)
    v2_rep, v3_rep = runs[0], runs[1]
    assert v3_rep.config.k == 3
    assert v3_rep.summary_metrics["pass_pow_k"] > v2_rep.summary_metrics["pass_pow_k"]
    assert v3_rep.summary_metrics["taboo_violation_rate"] == 0.0
    assert v3_rep.summary_metrics["avg_judge_score"] == 4.8
    assert guard.live_calls > 0
    assert diff is not None
    assert diff.counts["improved"] >= 5


def test_extraction_suite_v7_vs_v8():
    configs = default_matrix_configs("extraction")
    runs, diff, _ = run_suite_matrix("extraction", configs)
    v7_rep, v8_rep = runs[0], runs[1]
    assert (
        v8_rep.summary_metrics["v8_schema_accuracy"]
        > v7_rep.summary_metrics["v8_schema_accuracy"]
    )
    assert v8_rep.summary_metrics["pass_at_1"] == 1.0
    assert diff is not None
    assert diff.counts["improved"] > 0


def test_preference_suite_fusion_matrix():
    configs = default_matrix_configs("preference")
    runs, diff, _ = run_suite_matrix("preference", configs)
    kw_rep, _tags_rep, full_rep = runs
    assert full_rep.summary_metrics["taboo_violation_rate"] == 0.0
    assert full_rep.gate_passed is True
    assert full_rep.summary_metrics["dual_evidence_rate"] == 1.0
    assert full_rep.summary_metrics["recall_at_1"] >= kw_rep.summary_metrics["recall_at_1"]
    assert diff is not None


def test_csv_formula_injection_and_exporters():
    for dangerous in ("=SUM(A1)", "+cmd", "-1+1", "@evil", "\ttab", "\rcr"):
        assert sanitize_csv_cell(dangerous).startswith("'")
    assert sanitize_csv_cell("正常文本") == "正常文本"

    cfg = ConfigSnapshot(suite="harness", prompt_version="v3", git_commit="abc123")
    base = EvalRunReport(
        suite="harness",
        dataset_name="d",
        dataset_version="v1",
        label="base",
        config=cfg,
        summary_metrics={"pass_at_1": 0.5},
        case_results=[
            CaseResult("C1", "=CMD()", [], [TrialResult("C1", 1, True)], 1.0, 1.0, True),
            CaseResult("C2", "ok", [], [TrialResult("C2", 1, False)], 0.0, 0.0, False),
        ],
        gate_passed=True,
    )
    cand = EvalRunReport(
        suite="harness",
        dataset_name="d",
        dataset_version="v1",
        label="cand",
        config=cfg,
        summary_metrics={"pass_at_1": 0.5},
        case_results=[
            CaseResult("C1", "=CMD()", [], [TrialResult("C1", 1, False)], 0.0, 0.0, False),
            CaseResult("C2", "ok", [], [TrialResult("C2", 1, True)], 1.0, 1.0, True),
        ],
        gate_passed=True,
    )
    diff = compute_four_quadrant_diff(base, cand)
    assert diff.counts == {"regression": 1, "improved": 1, "both_pass": 0, "both_fail": 0}
    csv_out = export_csv([base, cand], diff=diff)
    assert "'=CMD()" in csv_out
    md_out = export_markdown([base, cand], diff=diff)
    assert "regression" in md_out and "improved" in md_out
    chart_out = json.loads(export_chart_json([base, cand], diff=diff))
    assert chart_out["schema_version"] == "1.0"
    assert len(chart_out["runs"]) == 2


def test_import_payload_db_suite_check_constraints():
    for suite in ("rag", "sensing", "harness", "extraction", "preference"):
        assert SUITE_TO_DB_SUITE[suite] in ("harness", "rag", "extract", "recommend")
    rep = run_suite("sensing", ConfigSnapshot(suite="sensing", policy_version="v2"))
    payload = build_import_payload(rep)
    assert payload["dataset"]["suite"] == "recommend"
    assert payload["run"]["suite"] == "recommend"
    assert payload["run"]["config_snapshot"]["run_key"] == rep.run_key
    assert payload["cases"]


def test_cli_all_suites_export_dir():
    tmp_dir = tempfile.mkdtemp(prefix="keeper_eval_test_")
    try:
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "", "EMBEDDING_API_KEY": ""}):
            rc = run_eval.main(["--suite", "all", "--export-dir", tmp_dir])
        assert rc == 0
        out_files = {p.name for p in pathlib.Path(tmp_dir).iterdir()}
        for s in ("rag", "sensing", "harness", "extraction", "preference"):
            assert f"{s}_report.md" in out_files
            assert f"{s}_report.csv" in out_files
            assert f"{s}_chart.json" in out_files
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
