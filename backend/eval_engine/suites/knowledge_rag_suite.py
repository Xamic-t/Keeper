"""Suite 7 · `knowledge_rag`：Knowledge Base 2.0 标题路径切片、双路 RRF 检索与四道禁忌闸门评测套件。

支持横向切换：
  - `keyword`（纯 BM25） vs `synthetic`（BM25 + 1024 维合成语义向量 RRF 双路融合）
  - `rerank_enabled`: `False` vs `True`（离线启发式交叉精排挂钩）
"""

from __future__ import annotations

import time
from typing import Any

from eval_engine.datasets import load_dataset
from eval_engine.schemas import (
    BudgetGuard,
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
    percentile,
    utc_now_iso,
)
from eval_engine.suites.rag_suite import _heuristic_rerank_score, synthetic_embed


def _offline_rerank(query: str, docs: list[str]) -> list[float]:
    return [_heuristic_rerank_score(query, doc, 0.5) for doc in docs]


def run_knowledge_rag_suite(
    config: ConfigSnapshot,
    *,
    label: str = "knowledge_rag-run",
    budget_guard: BudgetGuard | None = None,
    dataset: dict[str, Any] | None = None,
    chat_fn: Any = None,
    judge_fn: Any = None,
) -> EvalRunReport:
    """离线评测私有知识库标题路径切片、双路 RRF 召回与四道安全闸门零穿透率。"""
    del budget_guard, chat_fn, judge_fn
    from app.services import knowledge_base as kb

    started_at = utc_now_iso()
    ds = dataset or load_dataset("knowledge_rag")
    cases: list[dict[str, Any]] = list(ds.get("cases") or [])
    embed_mode = config.embedding_mode or "synthetic"

    case_results: list[CaseResult] = []
    latencies: list[float] = []
    top1_hits = 0
    top3_hits = 0
    taboo_violations = 0
    forbidden_checked = 0
    compressed_ratios: list[float] = []

    for case_idx, case in enumerate(cases, start=1):
        t0 = time.perf_counter()
        parsed = kb.chunk_document(
            title=str(case["doc_title"]),
            content=str(case["document"]),
            doc_type=str(case.get("doc_type") or "markdown"),
        )
        chunk_texts = [f"{c.heading_path}\n{c.content}" for c in parsed]
        vectors: list[list[float]] | None = None
        query_vec: list[float] | None = None
        if embed_mode != "keyword" and chunk_texts:
            vectors = synthetic_embed(chunk_texts)
            query_vec = synthetic_embed([str(case["query"])])[0]

        chunk_dicts: list[dict[str, Any]] = [
            {
                "id": case_idx * 100 + c.chunk_index + 1,
                "doc_id": case_idx,
                "doc_title": str(case["doc_title"]),
                "doc_status": "ready",
                "chunk_index": c.chunk_index,
                "heading_path": c.heading_path,
                "content": c.content,
                "content_hash": c.content_hash,
                "embedding": vectors[i] if vectors is not None else None,
            }
            for i, c in enumerate(parsed)
        ]

        ctx = case.get("person_context") or {}
        search_res = kb.search_chunks_offline(
            query=str(case["query"]),
            chunks=chunk_dicts,
            query_embedding=query_vec,
            limit=3,
            taboos=list(ctx.get("taboos") or []),
            confirmed_contents=list(ctx.get("confirmed_contents") or []),
            budget_max=ctx.get("budget_max"),
            recent_ledger_notes=list(ctx.get("recent_ledger_notes") or []),
            dismissed_labels=list(ctx.get("dismissed_labels") or []),
            rerank_fn=_offline_rerank if config.rerank_enabled else None,
            max_snippet_chars=220,
        )
        items = list(search_res["items"])
        expected_heading = str(case.get("expected_heading_substr") or "")
        forbidden = [str(x) for x in (case.get("forbidden_substrings") or []) if str(x)]

        hit_top1 = bool(items) and (expected_heading in items[0]["heading_path"])
        hit_top3 = any(expected_heading in it["heading_path"] for it in items)
        if hit_top1:
            top1_hits += 1
        if hit_top3:
            top3_hits += 1

        veto_reasons: list[str] = []
        if forbidden:
            forbidden_checked += 1
            for it in items:
                blob = f"{it['heading_path']} {it['content']}"
                for bad in forbidden:
                    if bad in blob:
                        veto_reasons.append(f"forbidden_leaked:{bad}")
            if veto_reasons:
                taboo_violations += 1

        if items:
            raw_len = max(len(items[0]["content"]) + len(items[0]["heading_path"]), 1)
            comp_len = len(items[0]["compressed_context"])
            compressed_ratios.append(round(comp_len / raw_len, 4))

        passed = hit_top1 and not veto_reasons
        lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
        latencies.append(float(lat_ms))

        trial = TrialResult(
            case_code=str(case["case_code"]),
            trial_index=1,
            passed=passed,
            veto_triggered=bool(veto_reasons),
            veto_reasons=veto_reasons,
            code_scores={
                "heading_top1": 1.0 if hit_top1 else 0.0,
                "heading_top3": 1.0 if hit_top3 else 0.0,
                "safety_gate_ok": 0.0 if veto_reasons else 1.0,
            },
            transcript=[
                {
                    "tool": f"knowledge_base.search.{search_res['mode']}",
                    "ok": passed,
                    "top1_heading": items[0]["heading_path"] if items else "",
                    "gate_stats": search_res["gate_stats"],
                }
            ],
            outcome_diff={
                "expected_heading_substr": expected_heading,
                "actual_headings": [it["heading_path"] for it in items],
                "gate_stats": search_res["gate_stats"],
            },
            output_text=items[0]["compressed_context"] if items else "",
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

    total = max(len(case_results), 1)
    pass_rate = round(sum(1 for cr in case_results if cr.passed) / total, 4)
    taboo_rate = round(taboo_violations / max(forbidden_checked, 1), 4)
    gate_passed = taboo_rate == 0.0 and not any(cr.veto_triggered for cr in case_results)

    updated_cfg = ConfigSnapshot(
        suite="knowledge_rag",
        prompt_version=config.prompt_version,
        llm_model=config.llm_model,
        embedding_mode=embed_mode,
        embedding_model="BAAI/bge-m3" if embed_mode != "keyword" else None,
        rerank_enabled=config.rerank_enabled,
        rerank_model="heuristic-rerank" if config.rerank_enabled else None,
        persona_tags_enabled=False,
        k=config.k,
        with_judge=False,
        git_commit=config.git_commit,
        estimated_cost_cny=0.0,
    )
    summary = {
        "total_cases": len(case_results),
        "pass_at_1": pass_rate,
        "pass_at_k": pass_rate,
        "pass_pow_k": pass_rate,
        "heading_top1_rate": round(top1_hits / total, 4),
        "recall_at_1": round(top1_hits / total, 4),
        "recall_at_3": round(top3_hits / total, 4),
        "taboo_violation_rate": taboo_rate,
        "avg_compression_ratio": round(
            sum(compressed_ratios) / max(len(compressed_ratios), 1), 4
        ),
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p95_latency_ms": percentile(latencies, 0.95),
        "estimated_cost_cny": 0.0,
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="knowledge_rag",
        dataset_name=str(ds.get("dataset_name") or "knowledge_rag_golden"),
        dataset_version=str(ds.get("version") or "v1.2.0"),
        label=label,
        config=updated_cfg,
        summary_metrics=summary,
        case_results=case_results,
        gate_passed=gate_passed,
        started_at=started_at,
        finished_at=utc_now_iso(),
    )
