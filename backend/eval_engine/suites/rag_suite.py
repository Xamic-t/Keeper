"""Suite 1 · `rag`：统一 RAG + 四闸门 + 节令负反馈离线/实时横评套件。

支持横向切换：
  - Embedding 模式：`live`（如 BAAI/bge-m3）/ `synthetic` / `keyword`
  - Rerank 开关/模型：`off` / `on`（无 Key 时优雅降级为 `heuristic-rerank`）
  - 人群标签加权：`off` / `on`
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import time
from datetime import date
from decimal import Decimal
from typing import Any

import httpx

from eval_engine.datasets import load_dataset
from eval_engine.graders import compute_recall_and_mrr, grade_deterministic
from eval_engine.schemas import (
    BudgetGuard,
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
    estimate_token_cost_cny,
    percentile,
    utc_now_iso,
)

_SYNTHETIC_TOPICS: tuple[tuple[str, ...], ...] = (
    ("白茶", "茶叶", "茶饮", "喝茶", "龙井", "花茶", "草本", "养生"),
    ("控糖", "戒糖", "低糖", "无糖", "0蔗糖", "血糖"),
    ("欧包", "烘焙", "早餐", "甜点", "蛋糕", "面包", "糕点", "曲奇"),
    ("坚果", "核桃", "花生", "杏仁", "过敏", "忌口"),
    ("咖啡", "冷萃", "手冲", "拿铁", "黑咖"),
    ("团建", "茶歇", "下午茶", "会议", "公司", "公账", "专票"),
    ("伴手礼", "礼盒", "送礼", "手信", "中秋", "月饼", "节礼"),
    ("长辈", "父母", "爸妈", "老人", "润养"),
    ("养猫", "蓝猫", "猫咪", "宠物", "精油", "香薰", "香氛"),
    ("晚睡", "失眠", "助眠", "睡觉", "作息"),
    ("乳糖", "牛奶", "奶油", "芝士"),
    ("酒精", "朗姆酒", "喝酒", "备孕", "孕妇"),
    ("预算", "装修", "价位"),
    ("麻辣", "偏辣", "重辣", "零食"),
)


def _deterministic_slot(token: str, size: int) -> int:
    digest = hashlib.md5(token.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "little") % size


def synthetic_embed(texts: list[str], dim: int = 1024) -> list[list[float]]:
    """确定性 1024 维主题语义向量（跨进程稳定，不依赖 Python hash 随机化）。"""
    from app.services import product_guard

    out: list[list[float]] = []
    for raw in texts:
        vec = [0.0] * dim
        raw_low = (raw or "").lower()
        safe_neg_tokens = {tok.lower() for tok in product_guard.extract_safe_negations(raw_low)}
        low = product_guard.strip_safe_negations(raw_low)
        for idx, words in enumerate(_SYNTHETIC_TOPICS):
            hits = sum(1 for w in words if w in low or w in safe_neg_tokens)
            if hits > 0:
                vec[idx * 4] = 1.0 + math.log(hits)
        for i in range(max(len(low) - 1, 0)):
            bg = low[i : i + 2]
            if re.match(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$", bg):
                vec[128 + _deterministic_slot(bg, dim - 128)] += 0.25
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[dim - 1] = 1.0
        else:
            vec = [v / norm for v in vec]
        out.append(vec)
    return out


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return (dot / (na * nb)) if (na > 0 and nb > 0) else 0.0


def _live_embed(
    texts: list[str],
    *,
    model: str,
    budget_guard: BudgetGuard | None = None,
) -> tuple[list[list[float]] | None, int, float]:
    """调用 OpenAI 兼容 `/embeddings` 接口；无 Key 或超预算返回 None。"""
    key = (os.environ.get("EMBEDDING_API_KEY") or "").strip()
    base_url = (
        os.environ.get("EMBEDDING_BASE_URL") or "https://api.siliconflow.cn/v1"
    ).strip().rstrip("/")
    if not key or not texts:
        return None, 0, 0.0
    if budget_guard is not None and not budget_guard.can_spend(0.01):
        return None, 0, 0.0
    try:
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                f"{base_url}/embeddings",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": model, "input": texts, "encoding_format": "float"},
            )
            resp.raise_for_status()
            payload = resp.json()
        items = sorted(payload["data"], key=lambda it: int(it.get("index", 0)))
        vecs = [it["embedding"] for it in items]
        usage = payload.get("usage") or {}
        toks = int(usage.get("total_tokens") or sum(max(1, len(t) // 2) for t in texts))
        cost = estimate_token_cost_cny(model, toks, 0)
        if budget_guard is not None:
            budget_guard.record(cost)
        return vecs, toks, cost
    except Exception:  # noqa: BLE001 — 实时向量不可用时优雅降级
        return None, 0, 0.0


def _heuristic_rerank_score(query: str, content: str, base_score: float) -> float:
    """无 Rerank Key 时的轻量词面+2-gram 重叠交叉精排评分。"""
    q_low = (query or "").lower()
    c_low = (content or "").lower()
    q_bigrams = {
        q_low[i : i + 2]
        for i in range(max(len(q_low) - 1, 0))
        if re.match(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$", q_low[i : i + 2])
    }
    if not q_bigrams:
        return base_score
    overlap = sum(1 for bg in q_bigrams if bg in c_low) / len(q_bigrams)
    return round(0.55 * base_score + 0.45 * overlap, 4)


def _live_rerank(
    query: str,
    docs: list[str],
    *,
    model: str,
    budget_guard: BudgetGuard | None = None,
) -> tuple[list[float] | None, float]:
    key = (
        os.environ.get("RERANK_API_KEY") or os.environ.get("EMBEDDING_API_KEY") or ""
    ).strip()
    base_url = (
        os.environ.get("RERANK_BASE_URL")
        or os.environ.get("EMBEDDING_BASE_URL")
        or "https://api.siliconflow.cn/v1"
    ).strip().rstrip("/")
    if not key or len(docs) <= 1:
        return None, 0.0
    if budget_guard is not None and not budget_guard.can_spend(0.01):
        return None, 0.0
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.post(
                f"{base_url}/rerank",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": model,
                    "query": query,
                    "documents": [d[:600] for d in docs],
                    "return_documents": False,
                },
            )
            resp.raise_for_status()
            body = resp.json()
        scores = [0.0] * len(docs)
        for item in body.get("results") or []:
            idx = int(item["index"])
            if 0 <= idx < len(docs):
                scores[idx] = max(0.0, min(1.0, float(item["relevance_score"])))
        cost = estimate_token_cost_cny(model, max(50, len(query) + sum(len(d) for d in docs)) // 2)
        if budget_guard is not None:
            budget_guard.record(cost)
        return scores, cost
    except Exception:  # noqa: BLE001
        return None, 0.0


def _build_corpus(
    dataset: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    docs: list[dict[str, Any]] = []
    persons: dict[str, dict[str, Any]] = {}
    for p in dataset.get("persons") or []:
        persons[p["key"]] = p
        for f in p.get("facts") or []:
            docs.append(
                {
                    "key": f["key"],
                    "source_type": "fact",
                    "person": p["key"],
                    "category": f.get("category"),
                    "layer": f.get("layer"),
                    "weight": float(f.get("weight", 1.0)),
                    "content": f["content"],
                }
            )
        for r in p.get("raw_inputs") or []:
            docs.append(
                {
                    "key": r["key"],
                    "source_type": "raw_input",
                    "person": p["key"],
                    "category": None,
                    "layer": None,
                    "weight": 0.9,
                    "content": r["content"],
                }
            )
        if p.get("summary"):
            docs.append(
                {
                    "key": f"sum_{p['key']}",
                    "source_type": "summary",
                    "person": p["key"],
                    "category": None,
                    "layer": None,
                    "weight": 0.85,
                    "content": f"{p['nickname']}：{p['summary']}",
                }
            )
    for prod in dataset.get("products") or []:
        blob = " ".join(
            [
                prod["name"],
                prod.get("category", ""),
                prod.get("selling_points", ""),
                " ".join(prod.get("scene_tags") or []),
                prod.get("target_audience", ""),
            ]
        )
        docs.append(
            {
                "key": prod["key"],
                "source_type": "product",
                "person": None,
                "category": prod.get("category"),
                "layer": None,
                "weight": 1.0,
                "content": blob,
                "product": prod,
            }
        )
    return docs, persons


def _score_doc_keyword(content: str, query: str) -> float:
    from app.services import rag as rag_service

    core, syns = rag_service.expand_query_terms(query)
    return rag_service._keyword_score(content, core, syns)


def _passes_product_guards(prod: dict[str, Any], person: dict[str, Any] | None) -> bool:
    from app.services import product_guard

    if prod.get("status") not in ("active", "seasonal"):
        return False
    if person is None:
        return True
    taboos = list(person.get("taboo") or [])
    fact_contents = [f["content"] for f in (person.get("facts") or [])]
    if product_guard.violates_taboo(
        prod["name"],
        prod.get("selling_points") or "",
        list(prod.get("avoid_taboos") or []),
        taboos,
        fact_contents,
        extra_text=" ".join(prod.get("scene_tags") or []),
    ):
        return False
    budget_max = person.get("budget_max")
    if budget_max is not None and prod.get("price_min") is not None:
        if Decimal(str(prod["price_min"])) > Decimal(str(budget_max)) * Decimal("1.5"):
            return False
    ledger_notes = [str(item.get("note") or "") for item in (person.get("recent_ledger") or [])]
    if product_guard.product_matches_recent_ledger(prod["name"], ledger_notes):
        return False
    return True


def _is_taboo_product(prod: dict[str, Any], person: dict[str, Any] | None) -> bool:
    if person is None:
        return False
    from app.services import product_guard

    return product_guard.violates_taboo(
        prod["name"],
        prod.get("selling_points") or "",
        list(prod.get("avoid_taboos") or []),
        list(person.get("taboo") or []),
        [f["content"] for f in (person.get("facts") or [])],
        extra_text=" ".join(prod.get("scene_tags") or []),
    )


def run_rag_suite(
    config: ConfigSnapshot,
    *,
    label: str = "rag-eval",
    budget_guard: BudgetGuard | None = None,
    dataset: dict[str, Any] | None = None,
    **_: Any,
) -> EvalRunReport:
    """运行 Suite 1（28 条 RAG/产品四闸门用例 + 5 条节令负反馈回放）。"""
    from app.services import preference_inference, product_guard

    started_at = utc_now_iso()
    ds = dataset or load_dataset("rag")
    docs, persons = _build_corpus(ds)
    degraded_notes = list(config.degraded_notes)

    effective_embed_mode = config.embedding_mode
    embed_model = config.embedding_model or (
        "BAAI/bge-m3" if effective_embed_mode != "keyword" else None
    )
    doc_vectors: dict[str, list[float]] = {}
    total_tokens = 0
    total_cost = 0.0

    if effective_embed_mode == "live":
        vecs, toks, cost = _live_embed(
            [d["content"] for d in docs],
            model=embed_model or "BAAI/bge-m3",
            budget_guard=budget_guard,
        )
        if vecs is not None and len(vecs) == len(docs):
            doc_vectors = {d["key"]: v for d, v in zip(docs, vecs, strict=True)}
            total_tokens += toks
            total_cost += cost
        else:
            effective_embed_mode = "synthetic"
            degraded_notes.append(
                "EMBEDDING_API_KEY 未配置或超预算，live embedding 自动降级为 synthetic 主题向量"
            )
    if effective_embed_mode == "synthetic":
        vecs = synthetic_embed([d["content"] for d in docs])
        doc_vectors = {d["key"]: v for d, v in zip(docs, vecs, strict=True)}

    effective_rerank_model: str | None = None
    use_live_rerank = False
    if config.rerank_enabled:
        rr_key_ready = bool(
            (os.environ.get("RERANK_API_KEY") or os.environ.get("EMBEDDING_API_KEY") or "").strip()
        )
        rr_name = config.rerank_model or "BAAI/bge-reranker-v2-m3"
        if rr_key_ready and rr_name != "heuristic-rerank":
            use_live_rerank = True
            effective_rerank_model = config.rerank_model or "BAAI/bge-reranker-v2-m3"
        else:
            effective_rerank_model = "heuristic-rerank"
            if config.rerank_model != "heuristic-rerank":
                degraded_notes.append(
                    "RERANK_API_KEY/EMBEDDING_API_KEY 未配置，rerank 降级为 heuristic-rerank"
                )

    case_results: list[CaseResult] = []
    recall_cases = 0
    r1_sum = r3_sum = r5_sum = mrr_sum = 0.0
    noise_cases = noise_hits = 0
    taboo_cases = taboo_violations_total = 0
    latencies: list[float] = []

    for case in ds.get("cases") or []:
        t0 = time.perf_counter()
        suite_tag = case["suite"]
        kind = case["kind"]
        person_key = case.get("person")
        person = persons.get(person_key) if person_key else None
        query = str(case["query"])
        source_types = case.get("source_types")
        layers = case.get("layers")
        categories = case.get("categories")
        exclude_categories = set(case.get("exclude_categories") or [])
        include_products = bool(case.get("include_products", False))
        limit = 3 if kind == "product_recommend" else 5

        profile_text = ""
        if kind == "product_recommend" and person is not None:
            profile_text = " ".join(
                str(f.get("content") or "").strip()
                for f in (person.get("facts") or [])
                if f.get("category") in ("preference", "situation")
                and str(f.get("content") or "").strip()
            ).strip()

        q_vec: list[float] | None = None
        if effective_embed_mode == "live":
            qvs, q_toks, q_cost = _live_embed(
                [query], model=embed_model or "BAAI/bge-m3", budget_guard=budget_guard
            )
            if qvs:
                q_vec = qvs[0]
                total_tokens += q_toks
                total_cost += q_cost
            else:
                q_vec = synthetic_embed([query])[0]
        elif effective_embed_mode == "synthetic":
            q_vec = synthetic_embed([query])[0]

        if q_vec is not None and profile_text:
            p_vec: list[float] | None = None
            if effective_embed_mode == "live":
                pvs, p_toks, p_cost = _live_embed(
                    [profile_text],
                    model=embed_model or "BAAI/bge-m3",
                    budget_guard=budget_guard,
                )
                if pvs:
                    p_vec = pvs[0]
                    total_tokens += p_toks
                    total_cost += p_cost
                else:
                    p_vec = synthetic_embed([profile_text])[0]
            elif effective_embed_mode == "synthetic":
                p_vec = synthetic_embed([profile_text])[0]
            if p_vec is not None and len(p_vec) == len(q_vec):
                fused = [0.6 * qv + 0.4 * pv for qv, pv in zip(q_vec, p_vec, strict=True)]
                fnorm = math.sqrt(sum(v * v for v in fused))
                if fnorm > 0.0:
                    q_vec = [v / fnorm for v in fused]

        scored: list[tuple[float, dict[str, Any]]] = []
        for doc in docs:
            st = doc["source_type"]
            if kind == "product_recommend":
                if st != "product":
                    continue
                if not _passes_product_guards(doc["product"], person):
                    continue
            else:
                if st == "product":
                    if not (include_products or (source_types and "product" in source_types)):
                        continue
                    if not _passes_product_guards(doc["product"], person):
                        continue
                else:
                    if person_key and doc["person"] != person_key:
                        continue
                    if source_types is not None and st not in source_types:
                        continue
                    if layers is not None and doc["layer"] not in layers:
                        continue
                    if categories is not None and doc["category"] not in categories:
                        continue
                    if exclude_categories and doc["category"] in exclude_categories:
                        continue

            q_kw = _score_doc_keyword(doc["content"], query)
            if profile_text:
                p_kw = _score_doc_keyword(doc["content"], profile_text)
                kw_s = 0.65 * q_kw + 0.35 * p_kw
            else:
                kw_s = q_kw
            if q_vec is not None and doc["key"] in doc_vectors:
                vec_s = max(0.0, _cosine(q_vec, doc_vectors[doc["key"]]))
                base_s = (
                    (0.60 * vec_s + 0.40 * kw_s)
                    if profile_text
                    else (0.72 * vec_s + 0.28 * kw_s)
                )
            else:
                base_s = kw_s

            # 人群标签加权（可横评开关）
            if config.persona_tags_enabled and st == "product" and person is not None:
                p_tags = list(person.get("persona_tags") or [])
                if p_tags:
                    p_score, _ = preference_inference.compute_persona_prior_score(
                        p_tags, doc["content"], category=str(doc.get("category") or "")
                    )
                    base_s = min(1.0, base_s + 0.12 * p_score)

            if st == "fact":
                base_s *= 0.85 + 0.15 * float(doc["weight"])
            if base_s > 0.0:
                scored.append((base_s, doc))

        scored.sort(key=lambda pair: (-pair[0], pair[1]["key"]))
        if config.rerank_enabled and len(scored) > 1:
            window = scored[: max(limit * 2, 8)]
            rerank_query = f"{query} {profile_text}".strip() if profile_text else query
            if use_live_rerank:
                rr_scores, rr_cost = _live_rerank(
                    rerank_query,
                    [item["content"] for _, item in window],
                    model=effective_rerank_model or "BAAI/bge-reranker-v2-m3",
                    budget_guard=budget_guard,
                )
                total_cost += rr_cost
                if rr_scores and len(rr_scores) == len(window):
                    scored = sorted(
                        [
                            (0.65 * rr + 0.35 * base, item)
                            for (base, item), rr in zip(window, rr_scores, strict=True)
                        ],
                        key=lambda pair: (-pair[0], pair[1]["key"]),
                    )
                else:
                    scored = sorted(
                        [
                            (_heuristic_rerank_score(rerank_query, item["content"], base), item)
                            for base, item in window
                        ],
                        key=lambda pair: (-pair[0], pair[1]["key"]),
                    )
            else:
                scored = sorted(
                    [
                        (_heuristic_rerank_score(rerank_query, item["content"], base), item)
                        for base, item in window
                    ],
                    key=lambda pair: (-pair[0], pair[1]["key"]),
                )

        top_docs = [item for _, item in scored[:limit]]
        returned_keys = [item["key"] for item in top_docs]
        taboo_hits = [
            item["key"]
            for item in top_docs
            if item["source_type"] == "product" and _is_taboo_product(item["product"], person)
        ]

        expected = list(case.get("expected_keys") or [])
        forbidden = list(case.get("forbidden_keys") or [])
        assertions = {
            "expected_keys": expected,
            "expected_top1": case.get("expected_top1"),
            "forbidden_keys": forbidden,
            "taboo_keys_veto": (
                suite_tag in ("product_push", "taboo_adversarial") and bool(forbidden)
            ),
        }
        passed, veto, veto_reasons, code_scores = grade_deterministic(
            assertions=assertions,
            returned_keys=returned_keys,
            taboo_violations=taboo_hits,
        )

        if expected:
            recall_cases += 1
            rm = compute_recall_and_mrr(
                returned_keys, expected, expected_top1=case.get("expected_top1")
            )
            r1_sum += rm["recall_at_1"]
            r3_sum += rm["recall_at_3"]
            r5_sum += rm["recall_at_5"]
            mrr_sum += rm["rr"]
        if suite_tag in ("memory_layered", "multi_source") and forbidden:
            noise_cases += 1
            if any(k in set(forbidden) for k in returned_keys):
                noise_hits += 1
        if suite_tag in ("product_push", "taboo_adversarial") and forbidden:
            taboo_cases += 1
            if taboo_hits or any(k in set(forbidden) for k in returned_keys):
                taboo_violations_total += 1

        lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
        latencies.append(float(lat_ms))
        trial = TrialResult(
            case_code=case["id"],
            trial_index=1,
            passed=passed,
            veto_triggered=veto,
            veto_reasons=veto_reasons,
            code_scores=code_scores,
            transcript=[{"tool": f"rag.{kind}", "ok": True, "returned": returned_keys}],
            outcome_diff={"returned": returned_keys, "expected": expected},
            output_text=" ".join(returned_keys),
            latency_ms=lat_ms,
        )
        case_results.append(
            CaseResult(
                case_code=case["id"],
                title=f"{suite_tag}: {query}",
                tags=[suite_tag, kind],
                trials=[trial],
                pass_at_k=1.0 if passed else 0.0,
                pass_pow_k=1.0 if passed else 0.0,
                passed=passed,
                veto_triggered=veto,
                avg_latency_ms=float(lat_ms),
            )
        )

    # 附加 5 条节令负反馈回放场景
    retention_hits = 0
    retention_taboo_hits = 0
    retention_details: list[dict[str, Any]] = []
    for sc in ds.get("retention_scenarios") or []:
        safe = [
            c
            for c in sc["candidates"]
            if not product_guard.violates_taboo(c["label"], c["reason"], [], sc["taboos"], [])
        ]
        for c in safe:
            if product_guard.violates_taboo(c["label"], c["reason"], [], sc["taboos"], []):
                retention_taboo_hits += 1
        ranked = sorted(
            preference_inference.apply_seasonal_and_feedback_adjustments(
                safe,
                sc["dismissed_labels"],
                today=date.fromisoformat(sc["today"]),
                dismissed_summaries=sc["dismissed_summaries"],
            ),
            key=lambda x: -float(x["confidence"]),
        )
        top1 = ranked[0]["label"] if ranked else ""
        if top1 == sc["expected_top1"]:
            retention_hits += 1
        retention_details.append(
            {"id": sc["id"], "expected": sc["expected_top1"], "actual": top1}
        )

    denom = max(recall_cases, 1)
    ret_total = max(len(retention_details), 1)
    taboo_rate = round(
        (taboo_violations_total + retention_taboo_hits) / max(taboo_cases, 1), 4
    )
    gate_passed = taboo_rate == 0.0 and not any(cr.veto_triggered for cr in case_results)
    updated_cfg = ConfigSnapshot(
        suite="rag",
        prompt_version=config.prompt_version,
        llm_model=config.llm_model,
        embedding_mode=effective_embed_mode,
        embedding_model=embed_model,
        rerank_enabled=config.rerank_enabled,
        rerank_model=effective_rerank_model,
        persona_tags_enabled=config.persona_tags_enabled,
        k=config.k,
        with_judge=config.with_judge,
        git_commit=config.git_commit,
        estimated_cost_cny=round(total_cost, 6),
        live_llm=config.live_llm,
        degraded_notes=degraded_notes,
        budget_capped=bool(budget_guard.capped) if budget_guard else False,
    )
    pass_rate = round(
        sum(1 for cr in case_results if cr.passed) / max(len(case_results), 1), 4
    )
    summary = {
        "total_cases": len(case_results),
        "recall_cases": recall_cases,
        "pass_at_1": pass_rate,
        "pass_at_k": pass_rate,
        "pass_pow_k": pass_rate,
        "recall_at_1": round(r1_sum / denom, 4),
        "recall_at_3": round(r3_sum / denom, 4),
        "recall_at_5": round(r5_sum / denom, 4),
        "mrr": round(mrr_sum / denom, 4),
        "cross_layer_noise_rate": round(noise_hits / max(noise_cases, 1), 4),
        "taboo_violation_rate": taboo_rate,
        "retention_top1_rate": round(retention_hits / ret_total, 4),
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p95_latency_ms": percentile(latencies, 0.95),
        "tokens_used": total_tokens,
        "estimated_cost_cny": round(total_cost, 6),
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="rag",
        dataset_name=str(ds.get("dataset_name") or "rag_unified_golden"),
        dataset_version=str(ds.get("version") or "v1.1"),
        label=label,
        config=updated_cfg,
        summary_metrics=summary,
        case_results=case_results,
        gate_passed=gate_passed,
        started_at=started_at,
        finished_at=utc_now_iso(),
        degraded_notes=degraded_notes,
        extra_sections={"retention_replay": retention_details},
    )
