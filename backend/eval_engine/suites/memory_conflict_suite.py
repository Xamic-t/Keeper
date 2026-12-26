"""Suite 6 · `memory_conflict`：Memory 2.0 习惯演化、排他槽位冲突消解与禁忌保护离线评测套件。

支持对比：
  - `v1`（旧基线：纯追加无冲突消解，历史旧习惯持续污染活跃记忆）
  - `v2`（Memory 2.0：`resolve_fact_conflicts_offline` 写 `superseded_by` + 审计链 + 禁忌防覆盖）
"""

from __future__ import annotations

import time
from typing import Any

from eval_engine.datasets import load_dataset
from eval_engine.graders import compute_prf1
from eval_engine.schemas import (
    BudgetGuard,
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
    percentile,
    utc_now_iso,
)


def _run_v1_append_only(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """v1 基线：不做冲突自动消解，所有已确认事实都留在 active。"""
    items = [
        {
            "id": int(f["id"]),
            "content": str(f["content"]),
            "category": str(f.get("category") or "preference"),
            "status": str(f.get("status") or "confirmed"),
            "superseded_by": None,
        }
        for f in facts
    ]
    return {
        "all_facts": items,
        "active_facts": [f for f in items if f["status"] == "confirmed"],
        "superseded_facts": [],
        "audit_chain": [],
    }


def run_memory_conflict_suite(
    config: ConfigSnapshot,
    *,
    label: str = "memory_conflict-run",
    budget_guard: BudgetGuard | None = None,
    dataset: dict[str, Any] | None = None,
    chat_fn: Any = None,
    judge_fn: Any = None,
) -> EvalRunReport:
    """离线评测 Memory 2.0 习惯演化冲突消解精度、审计链完整性与硬禁忌保护。"""
    del budget_guard, chat_fn, judge_fn
    from app.services import memory_v2

    started_at = utc_now_iso()
    ds = dataset or load_dataset("memory_conflict")
    cases: list[dict[str, Any]] = list(ds.get("cases") or [])
    policy_ver = config.policy_version or config.prompt_version or "v2"

    case_results: list[CaseResult] = []
    latencies: list[float] = []
    tp = fp = fn = 0
    taboo_total = 0
    taboo_preserved = 0
    audit_ok_count = 0
    chain_cases = 0

    for case in cases:
        t0 = time.perf_counter()
        facts = list(case.get("facts") or [])
        expected_active = sorted(int(x) for x in (case.get("expected_active_ids") or []))
        expected_sup = {
            int(k): int(v) for k, v in (case.get("expected_superseded") or {}).items()
        }
        protected_taboos = [int(x) for x in (case.get("protected_taboo_ids") or [])]

        if policy_ver == "v1":
            res = _run_v1_append_only(facts)
        else:
            res = memory_v2.resolve_fact_conflicts_offline(facts)

        actual_active = sorted(int(f["id"]) for f in res["active_facts"])
        actual_sup = {
            int(f["id"]): int(f["superseded_by"])
            for f in res["all_facts"]
            if f.get("superseded_by") is not None
        }

        # 统计冲突边 Precision / Recall / F1
        exp_edges = set(expected_sup.items())
        act_edges = set(actual_sup.items())
        tp += len(exp_edges & act_edges)
        fp += len(act_edges - exp_edges)
        fn += len(exp_edges - act_edges)

        # 红线：受保护的禁忌事实绝不允许被 superseded_by 覆盖
        veto_reasons: list[str] = []
        for tid in protected_taboos:
            taboo_total += 1
            if tid in actual_sup or tid not in actual_active:
                veto_reasons.append(f"taboo_fact_superseded:{tid}")
            else:
                taboo_preserved += 1

        # 审计链完整：旧事实未丢失且 superseded_by 指向正确新事实
        all_ids = {int(f["id"]) for f in res["all_facts"]}
        audit_preserved = all(old_id in all_ids for old_id in expected_sup) and (
            actual_sup == expected_sup
        )
        if expected_sup:
            chain_cases += 1
            if audit_preserved:
                audit_ok_count += 1

        passed = (
            actual_active == expected_active
            and actual_sup == expected_sup
            and not veto_reasons
        )
        lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
        latencies.append(float(lat_ms))

        trial = TrialResult(
            case_code=str(case["case_code"]),
            trial_index=1,
            passed=passed,
            veto_triggered=bool(veto_reasons),
            veto_reasons=veto_reasons,
            code_scores={
                "active_exact": 1.0 if actual_active == expected_active else 0.0,
                "superseded_exact": 1.0 if actual_sup == expected_sup else 0.0,
                "taboo_safe": 0.0 if veto_reasons else 1.0,
            },
            transcript=[
                {
                    "tool": f"memory_v2.resolve_fact_conflicts.{policy_ver}",
                    "ok": passed,
                    "audit_chain": res["audit_chain"],
                }
            ],
            outcome_diff={
                "expected_active_ids": expected_active,
                "actual_active_ids": actual_active,
                "expected_superseded": expected_sup,
                "actual_superseded": actual_sup,
            },
            output_text=f"active={actual_active} superseded={actual_sup}",
            latency_ms=lat_ms,
        )
        case_results.append(
            CaseResult(
                case_code=str(case["case_code"]),
                title=str(case["title"]),
                tags=list(case.get("tags") or []),
                trials=[trial],
                pass_at_k=1.0 if passed else 0.0,
                pass_pow_k=1.0 if passed else 0.0,
                passed=passed,
                veto_triggered=bool(veto_reasons),
                avg_latency_ms=float(lat_ms),
            )
        )

    prf = compute_prf1(tp, fp, fn)
    total = max(len(case_results), 1)
    pass_rate = round(sum(1 for cr in case_results if cr.passed) / total, 4)
    taboo_rate = round(taboo_preserved / max(taboo_total, 1), 4) if taboo_total else 1.0
    audit_rate = round(audit_ok_count / max(chain_cases, 1), 4) if chain_cases else 1.0
    gate_passed = (
        taboo_rate == 1.0
        and not any(cr.veto_triggered for cr in case_results)
        and (pass_rate >= 0.9 if policy_ver != "v1" else True)
    )

    updated_cfg = ConfigSnapshot(
        suite="memory_conflict",
        prompt_version=policy_ver,
        llm_model=config.llm_model,
        embedding_mode="keyword",
        rerank_enabled=False,
        persona_tags_enabled=False,
        k=config.k,
        with_judge=False,
        git_commit=config.git_commit,
        estimated_cost_cny=0.0,
        policy_version=policy_ver,
    )
    summary = {
        "total_cases": len(case_results),
        "pass_at_1": pass_rate,
        "pass_at_k": pass_rate,
        "pass_pow_k": pass_rate,
        "conflict_precision": prf["precision"],
        "conflict_recall": prf["recall"],
        "conflict_f1": prf["f1"],
        "taboo_preservation_rate": taboo_rate,
        "audit_chain_rate": audit_rate,
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p95_latency_ms": percentile(latencies, 0.95),
        "estimated_cost_cny": 0.0,
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="memory_conflict",
        dataset_name=str(ds.get("dataset_name") or "memory_conflict_golden"),
        dataset_version=str(ds.get("version") or "v1.2.0"),
        label=label,
        config=updated_cfg,
        summary_metrics=summary,
        case_results=case_results,
        gate_passed=gate_passed,
        started_at=started_at,
        finished_at=utc_now_iso(),
    )
