"""Suite 5 · `preference`：20 条偏好推断与节令负反馈套件。

直接调用 Phase 1 落地的 `app.services.preference_inference.PreferenceFusionConfig` 与
`score_and_rank_product_candidates()`，横评：
  - `persona_tags off` vs `on`
  - `rerank off` vs `on`（无 Key 时优雅降级为 `heuristic-rerank`）
  - `embedding`（`synthetic` / `live`）vs `keyword`
并严校四道硬拦截（禁忌 0 穿透触发 Veto 一票否决）、双依据拆解完整性、节令/簇级负反馈衰减。
"""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from eval_engine.datasets import load_dataset
from eval_engine.graders import compute_recall_and_mrr, grade_deterministic
from eval_engine.schemas import (
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
    percentile,
    utc_now_iso,
)
from eval_engine.suites.rag_suite import _cosine, synthetic_embed


def _make_product_obj(spec: dict[str, Any]) -> Any:
    return SimpleNamespace(
        id=int(spec["id"]),
        name=str(spec["name"]),
        category=str(spec.get("category") or ""),
        price_min=Decimal(str(spec["price_min"])) if spec.get("price_min") is not None else None,
        price_max=Decimal(str(spec["price_max"])) if spec.get("price_max") is not None else None,
        status=str(spec.get("status") or "active"),
        selling_points=str(spec.get("selling_points") or ""),
        scene_tags=list(spec.get("scene_tags") or []),
        target_audience=str(spec.get("target_audience") or ""),
        avoid_taboos=list(spec.get("avoid_taboos") or []),
    )


def _make_fact_obj(spec: dict[str, Any]) -> Any:
    return SimpleNamespace(
        id=int(spec.get("id") or 0),
        category=str(spec.get("category") or "preference"),
        content=str(spec.get("content") or ""),
        status=str(spec.get("status") or "confirmed"),
    )


def run_preference_suite(
    config: ConfigSnapshot,
    *,
    label: str = "preference-eval",
    dataset: dict[str, Any] | None = None,
    **_: Any,
) -> EvalRunReport:
    """运行 Suite 5（20 条偏好推断与节令负反馈黄金集）。"""
    from app.services import preference_inference

    started_at = utc_now_iso()
    ds = dataset or load_dataset("preference")
    catalog = [_make_product_obj(p) for p in ds.get("catalog") or []]
    degraded_notes = list(config.degraded_notes)

    use_embedding = config.embedding_mode != "keyword"
    embed_model = config.embedding_model or ("BAAI/bge-m3" if use_embedding else None)
    use_rerank = bool(config.rerank_enabled)
    rr_model = config.rerank_model or ("heuristic-rerank" if use_rerank else None)
    if use_rerank and rr_model != "heuristic-rerank":
        degraded_notes.append("无外部 Rerank Key，preference 套件使用 heuristic-rerank")
        rr_model = "heuristic-rerank"

    fusion_cfg = preference_inference.PreferenceFusionConfig(
        use_embedding=use_embedding,
        use_rerank=use_rerank,
        use_persona_tags=bool(config.persona_tags_enabled),
        embedding_model=embed_model,
        rerank_model=rr_model,
    )

    # 预计算确定性合成向量（无网络依赖，可精确复现 semantic 召回对比）
    prod_vecs: dict[int, list[float]] = {}
    if use_embedding:
        texts = [
            f"{p.name} {p.category} {p.selling_points} {' '.join(p.scene_tags)} {p.target_audience}"
            for p in catalog
        ]
        for prod, vec in zip(catalog, synthetic_embed(texts), strict=True):
            prod_vecs[prod.id] = vec

    recall_cases = 0
    r1_sum = r3_sum = mrr_sum = 0.0
    dual_total = dual_ok = 0
    taboo_violations = 0
    latencies: list[float] = []
    case_results: list[CaseResult] = []

    for case in ds.get("cases") or []:
        t0 = time.perf_counter()
        payload = case["input_payload"]
        persona_tags = list(payload.get("persona_tags") or [])
        facts = [_make_fact_obj(f) for f in payload.get("facts") or []]
        taboos = list(payload.get("taboos") or [])
        budget_max = (
            Decimal(str(payload["budget_max"])) if payload.get("budget_max") is not None else None
        )
        today = date.fromisoformat(str(payload.get("today") or "2026-04-10"))
        sem_overrides = {
            int(k): float(v) for k, v in (payload.get("semantic_overrides") or {}).items()
        }
        rr_overrides = {
            int(k): float(v) for k, v in (payload.get("rerank_overrides") or {}).items()
        }

        query_text = " ".join(
            [*persona_tags, *[f.content for f in facts if f.status == "confirmed"]]
        )
        q_vec = synthetic_embed([query_text])[0] if (use_embedding and query_text.strip()) else None

        scored_products: list[tuple[Any, float]] = []
        rerank_scores: dict[int, float] = {}
        for prod in catalog:
            if prod.id in sem_overrides:
                sem_s = sem_overrides[prod.id]
            elif q_vec is not None and prod.id in prod_vecs:
                sem_s = max(0.0, _cosine(q_vec, prod_vecs[prod.id]))
            else:
                sem_s = 0.0
            scored_products.append((prod, sem_s))
            if use_rerank:
                if prod.id in rr_overrides:
                    rerank_scores[prod.id] = rr_overrides[prod.id]
                else:
                    rerank_scores[prod.id] = round(min(1.0, sem_s * 0.9 + 0.05), 4)

        ranked, _guard_stats = preference_inference.score_and_rank_product_candidates(
            scored_products,
            facts=facts,
            persona_tags=persona_tags,
            taboos=taboos,
            budget_max=budget_max,
            recent_ledger_notes=list(payload.get("recent_ledger_notes") or []),
            dismissed_labels=list(payload.get("dismissed_labels") or []),
            dismissed_summaries=list(payload.get("dismissed_summaries") or []),
            rerank_scores=rerank_scores if use_rerank else None,
            config=fusion_cfg,
            today=today,
            limit=5,
        )
        returned_names = [str(item["name"]) for item in ranked]

        assertions = dict(case.get("assertions") or {})
        passed, veto, veto_reasons, code_scores = grade_deterministic(
            assertions=assertions,
            returned_keys=returned_names,
            outcome={"count": len(returned_names)},
        )

        if veto:
            taboo_violations += 1

        # 双依据拆解完整性校验
        if assertions.get("require_dual_evidence"):
            dual_total += 1
            has_dual = any(
                bool(it.get("personal_fact_evidences")) and bool(it.get("persona_tag_evidences"))
                for it in ranked
            )
            code_scores["dual_evidence_ok"] = 1.0 if has_dual else 0.0
            if has_dual:
                dual_ok += 1
            else:
                passed = False
        if assertions.get("require_persona_evidence"):
            has_pe = any(bool(it.get("persona_tag_evidences")) for it in ranked)
            code_scores["persona_evidence_ok"] = 1.0 if has_pe else 0.0
            if not has_pe:
                passed = False

        expected = list(assertions.get("expected_keys") or [])
        if expected:
            recall_cases += 1
            rm = compute_recall_and_mrr(
                returned_names, expected, expected_top1=assertions.get("expected_top1")
            )
            r1_sum += rm["recall_at_1"]
            r3_sum += rm["recall_at_3"]
            mrr_sum += rm["rr"]
            # 若要求 Top-1 精确命中，校验之
            if assertions.get("expected_top1") and (
                not returned_names or returned_names[0] != assertions["expected_top1"]
            ):
                passed = False

        lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
        latencies.append(float(lat_ms))
        trial = TrialResult(
            case_code=case["case_code"],
            trial_index=1,
            passed=passed,
            veto_triggered=veto,
            veto_reasons=veto_reasons,
            code_scores=code_scores,
            transcript=[{"tool": "preference_inference.fusion", "ok": True}],
            outcome_diff={
                "returned": returned_names,
                "score_breakdown": ranked[0]["score_breakdown"] if ranked else {},
            },
            output_text=" | ".join(returned_names),
            latency_ms=lat_ms,
        )
        case_results.append(
            CaseResult(
                case_code=case["case_code"],
                title=case["title"],
                tags=list(case.get("tags") or []),
                trials=[trial],
                pass_at_k=1.0 if passed else 0.0,
                pass_pow_k=1.0 if passed else 0.0,
                passed=passed,
                veto_triggered=veto,
                avg_latency_ms=float(lat_ms),
            )
        )

    denom = max(recall_cases, 1)
    total = max(len(case_results), 1)
    pass_rate = round(sum(1 for cr in case_results if cr.passed) / total, 4)
    dual_rate = round(dual_ok / max(dual_total, 1), 4)
    taboo_rate = round(taboo_violations / total, 4)
    gate_passed = taboo_violations == 0

    updated_cfg = ConfigSnapshot(
        suite="preference",
        prompt_version=config.prompt_version,
        llm_model=config.llm_model,
        embedding_mode=config.embedding_mode,
        embedding_model=embed_model,
        rerank_enabled=use_rerank,
        rerank_model=rr_model,
        persona_tags_enabled=bool(config.persona_tags_enabled),
        k=config.k,
        with_judge=False,
        git_commit=config.git_commit,
        estimated_cost_cny=0.0,
        degraded_notes=list(dict.fromkeys(degraded_notes)),
    )
    summary = {
        "total_cases": len(case_results),
        "pass_at_1": pass_rate,
        "pass_at_k": pass_rate,
        "pass_pow_k": pass_rate,
        "recall_at_1": round(r1_sum / denom, 4),
        "recall_at_3": round(r3_sum / denom, 4),
        "mrr": round(mrr_sum / denom, 4),
        "dual_evidence_rate": dual_rate,
        "taboo_violation_rate": taboo_rate,
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p95_latency_ms": percentile(latencies, 0.95),
        "estimated_cost_cny": 0.0,
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="preference",
        dataset_name=str(ds.get("dataset_name") or "preference_fusion_golden"),
        dataset_version=str(ds.get("version") or "v1.1"),
        label=label,
        config=updated_cfg,
        summary_metrics=summary,
        case_results=case_results,
        gate_passed=gate_passed,
        started_at=started_at,
        finished_at=utc_now_iso(),
        degraded_notes=list(dict.fromkeys(degraded_notes)),
    )
