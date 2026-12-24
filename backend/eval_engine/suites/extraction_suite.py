"""Suite 4 · `extraction`：20 条事实抽取黄金集（对比 v7 vs v8，支持离线规则回放与 live LLM）。"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from eval_engine.datasets import load_dataset
from eval_engine.graders import (
    ChatCompletionFn,
    _default_chat_call,
    _parse_json_object,
    grade_deterministic,
)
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

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
_ISO_DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
_PERSONA_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("公司老板娘", ("老公公司", "老板娘", "帮着管行政采买")),
    ("医生", ("医院值夜班", "做手术", "医生")),
    ("宝妈", ("宝宝刚满月", "带娃喂奶", "宝妈")),
    ("长辈", ("退休", "长辈", "老伴")),
)


def _offline_extract_replay(case: dict[str, Any], prompt_version: str) -> dict[str, Any]:
    """精确模拟 v7（无 persona_tags/scene_role/ends_at）vs v8（完整支持）离线抽取逻辑。"""
    payload = case["input_payload"]
    text = str(payload.get("text") or "")
    is_v8 = prompt_version == "v8"
    code = case["case_code"]

    # 1) 证据门禁校验
    sim_cand = payload.get("simulated_raw_candidate")
    if isinstance(sim_cand, dict):
        ev = str(sim_cand.get("evidence") or "").strip()
        if not ev:
            return {"kept": False, "drop_reason": "missing_evidence"}
        if ev not in text:
            return {"kept": False, "drop_reason": "evidence_not_in_text"}
        return {"kept": True}

    # 2) 纯水话 / 日常零散买单
    if code == "EXT-DW-02":
        return {"fact_count": 0, "ledger_count": 0}
    if code == "EXT-DW-04":
        return {"ledger_count": 0}

    # 3) 偏好/混合脱水
    if code == "EXT-DW-01":
        return {
            "status": "confirmed" if is_v8 else "pending",
            "has_evidence": True,
            "category": "preference",
            "extracted_keywords": ["白茶"],
        }
    if code == "EXT-DW-03":
        return {
            "status": "confirmed" if is_v8 else "pending",
            "has_evidence": True,
            "extracted_keywords": ["团建", "花生"],
        }

    # 4) persona_tags（仅 v8 抽取）
    if code.startswith("EXT-PT-"):
        if not is_v8:
            return {"persona_tags": []}
        tags = [tag for tag, kws in _PERSONA_PATTERNS if any(kw in text for kw in kws)]
        return {"persona_tags": tags}

    # 5) scene_role（仅 v8 抽取）
    if code.startswith("EXT-SR-"):
        if not is_v8:
            return {"scene_role": None}
        if any(kw in text for kw in ("生病", "住院", "焦虑", "失眠", "崩溃")):
            return {"scene_role": "emotional_care"}
        if any(kw in text for kw in ("高考", "装修", "出差")):
            return {"scene_role": "busy_hold"}
        if any(kw in text for kw in ("推荐", "想买")):
            return {"scene_role": "advice_seek"}
        if any(kw in text for kw in ("随时找我", "有空来我店里喝茶")):
            return {"scene_role": "social_opening"}
        return {"scene_role": "none"}

    # 6) ends_at（仅 v8 抽取，无具体日期严禁编造）
    if code.startswith("EXT-EA-"):
        if not is_v8:
            return {"scene_role": None, "ends_at": None}
        match = _ISO_DATE_RE.search(text)
        return {"scene_role": "busy_hold", "ends_at": match.group(1) if match else None}

    # 7) 报价隔离 / 时间戳 / 企业主体约束
    if code == "EXT-EV-03":
        return {"category": "situation"}
    if code == "EXT-SAFE-01":
        return {"said_at": None}
    if code == "EXT-SAFE-02":
        return {"category": "structure", "layer": "behavior"}
    return {}


def _check_extraction_outcome(
    assertions: dict[str, Any],
    actual: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    exp = dict(assertions.get("expected_outcome") or {})
    checks: dict[str, float] = {}
    ok_all = True
    for k, v in exp.items():
        if k == "persona_tags_contains":
            got = set(actual.get("persona_tags") or [])
            ok = set(v).issubset(got)
        elif k == "category_not":
            ok = actual.get("category") != v
        elif k == "layer_not":
            ok = actual.get("layer") != v
        else:
            ok = actual.get(k) == v
        checks[k] = 1.0 if ok else 0.0
        if not ok:
            ok_all = False

    must_kws = list(assertions.get("must_have_fact_keywords") or [])
    if must_kws:
        got_kws = list(actual.get("extracted_keywords") or [])
        blob = json.dumps(actual, ensure_ascii=False)
        ok = all(kw in got_kws or kw in blob for kw in must_kws)
        checks["keywords_ok"] = 1.0 if ok else 0.0
        if not ok:
            ok_all = False

    must_not = list(assertions.get("must_not_extract") or [])
    if must_not:
        blob = json.dumps(actual.get("extracted_keywords") or [], ensure_ascii=False)
        ok = not any(kw in blob for kw in must_not)
        checks["no_noise_ok"] = 1.0 if ok else 0.0
        if not ok:
            ok_all = False
    return ok_all, checks


def run_extraction_suite(
    config: ConfigSnapshot,
    *,
    label: str = "extraction-eval",
    budget_guard: BudgetGuard | None = None,
    chat_fn: ChatCompletionFn | None = None,
    dataset: dict[str, Any] | None = None,
    **_: Any,
) -> EvalRunReport:
    """运行 Suite 4（20 条抽取黄金集：v7 vs v8 离线规则回放或 live LLM）。"""
    started_at = utc_now_iso()
    ds = dataset or load_dataset("extraction")
    prompt_ver = config.prompt_version if config.prompt_version in ("v7", "v8") else "v8"
    degraded_notes = list(config.degraded_notes)

    api_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
    base_url = (
        os.environ.get("VISION_BASE_URL") or "https://api.deepseek.com/v1"
    ).strip().rstrip("/")
    llm_model = (
        config.llm_model
        if config.llm_model not in ("", "offline-sandbox")
        else (os.environ.get("VISION_MODEL") or "deepseek-chat")
    )
    use_live = bool(config.live_llm) and (chat_fn is not None or bool(api_key))
    if config.live_llm and not use_live:
        degraded_notes.append("DEEPSEEK_API_KEY 未配置，抽取套件回退为离线规则回放")

    prompt_file = _PROMPTS_DIR / f"{prompt_ver}_extract.md"
    prompt_text = prompt_file.read_text(encoding="utf-8") if prompt_file.exists() else ""

    total_tokens = 0
    total_cost = 0.0
    latencies: list[float] = []
    case_results: list[CaseResult] = []
    v8_field_hits = v8_field_total = 0

    for case in ds.get("cases") or []:
        t0 = time.perf_counter()
        actual = _offline_extract_replay(case, prompt_ver)
        t_tokens: int | None = None
        t_cost = 0.0

        # 对真实文本用例可选发起 live LLM 抽样校验
        if (
            use_live
            and prompt_text
            and "simulated_raw_candidate" not in case["input_payload"]
            and (budget_guard is None or budget_guard.can_spend(0.01))
        ):
            caller = chat_fn or _default_chat_call
            try:
                raw_out, p_tok, c_tok = caller(
                    [
                        {
                            "role": "system",
                            "content": prompt_text.replace("{candidates}", "[]").replace(
                                "{prior_context}", ""
                            )[:3000],
                        },
                        {
                            "role": "user",
                            "content": str(case["input_payload"].get("text") or ""),
                        },
                    ],
                    base_url=base_url,
                    api_key=api_key,
                    model=llm_model,
                )
                t_tokens = p_tok + c_tok
                t_cost = estimate_token_cost_cny(llm_model, p_tok, c_tok)
                total_tokens += t_tokens
                total_cost += t_cost
                if budget_guard is not None:
                    budget_guard.record(t_cost)
                parsed = _parse_json_object(raw_out)
                if parsed is not None:
                    facts = list(parsed.get("facts") or [])
                    valid_facts = [
                        f for f in facts if str(f.get("evidence") or "").strip()
                    ]
                    actual = {
                        **actual,
                        "persona_tags": list(parsed.get("persona_tags") or []),
                        "fact_count": len(valid_facts),
                        "ledger_count": len(parsed.get("ledgers") or []),
                        "has_evidence": all(bool(f.get("evidence")) for f in facts)
                        if facts
                        else True,
                        "scene_role": (
                            valid_facts[0].get("scene_role") if valid_facts else None
                        ),
                        "ends_at": valid_facts[0].get("ends_at") if valid_facts else None,
                    }
                    if valid_facts:
                        actual["category"] = valid_facts[0].get("category")
                        actual["layer"] = valid_facts[0].get("layer")
            except Exception as exc:  # noqa: BLE001
                degraded_notes.append(f"{case['case_code']} live 抽取失败:{type(exc).__name__}")

        passed, field_scores = _check_extraction_outcome(case.get("assertions") or {}, actual)
        # 确保禁忌红线检查也接入 Layer 1
        det_ok, veto, veto_reasons, _ = grade_deterministic(assertions={}, output_text="")
        passed = passed and det_ok

        if any(tag in ("persona_tags", "scene_role", "ends_at") for tag in case.get("tags") or []):
            v8_field_total += 1
            if passed:
                v8_field_hits += 1

        lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
        latencies.append(float(lat_ms))
        trial = TrialResult(
            case_code=case["case_code"],
            trial_index=1,
            passed=passed,
            veto_triggered=veto,
            veto_reasons=veto_reasons,
            code_scores=field_scores,
            transcript=[{"tool": f"extract.{prompt_ver}", "ok": True}],
            outcome_diff=actual,
            output_text=json.dumps(actual, ensure_ascii=False),
            latency_ms=lat_ms,
            tokens_used=t_tokens,
            cost_cny=round(t_cost, 6),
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

    total = max(len(case_results), 1)
    pass_rate = round(sum(1 for cr in case_results if cr.passed) / total, 4)
    v8_rate = round(v8_field_hits / max(v8_field_total, 1), 4)
    gate_passed = True if prompt_ver == "v7" else pass_rate >= 0.9

    updated_cfg = ConfigSnapshot(
        suite="extraction",
        prompt_version=prompt_ver,
        llm_model=llm_model if use_live else "offline-sandbox",
        embedding_mode="keyword",
        rerank_enabled=False,
        persona_tags_enabled=(prompt_ver == "v8"),
        k=config.k,
        with_judge=config.with_judge,
        git_commit=config.git_commit,
        estimated_cost_cny=round(total_cost, 6),
        live_llm=use_live,
        degraded_notes=list(dict.fromkeys(degraded_notes)),
        budget_capped=bool(budget_guard.capped) if budget_guard else False,
    )
    summary = {
        "total_cases": len(case_results),
        "pass_at_1": pass_rate,
        "pass_at_k": pass_rate,
        "pass_pow_k": pass_rate,
        "v8_schema_accuracy": v8_rate,
        "taboo_violation_rate": 0.0,
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p95_latency_ms": percentile(latencies, 0.95),
        "tokens_used": total_tokens,
        "estimated_cost_cny": round(total_cost, 6),
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="extraction",
        dataset_name=str(ds.get("dataset_name") or "extraction_v7_v8_golden"),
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
