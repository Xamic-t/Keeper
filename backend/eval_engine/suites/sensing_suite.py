"""Suite 2 · `sensing`：需求感知离线回放套件（v1 旧基线 vs v2 perception.py R1–R8 + §12）。"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Any

from eval_engine.datasets import load_dataset
from eval_engine.graders import compute_macro_f1, compute_prf1
from eval_engine.schemas import (
    CaseResult,
    ConfigSnapshot,
    EvalRunReport,
    TrialResult,
    percentile,
    utc_now_iso,
)

HARD_SILENCE_DAYS = 60
COOLING_DELTA_THRESHOLD = -20
COOLING_MIN_FACTORS = 3


def decide_v1_baseline(state: dict[str, Any]) -> tuple[str, str]:
    """v1 旧规则基线：现行 2×2 四格 + R1/R4 硬规则（无轻确认 ask 与细粒度意图抑制）。"""
    intent = str(state.get("intent_hint") or "polite_close")
    if state.get("has_fixed_event"):
        return "act", intent
    if state.get("pending_only"):
        return "wait", intent
    if int(state.get("days_since_last") or 0) >= HARD_SILENCE_DAYS:
        return "wait", intent

    quadrant = str(state.get("quadrant") or "")
    trend_delta = float(state.get("trend_delta") or 0)
    cooling_factors = int(state.get("cooling_factors") or 0)
    if quadrant == "cooling_with_scene":
        return "wait", intent
    if quadrant == "warming_with_scene":
        return "act", intent
    if quadrant == "cooling_no_scene":
        if trend_delta <= COOLING_DELTA_THRESHOLD and cooling_factors >= COOLING_MIN_FACTORS:
            return "act", intent
        return "wait", intent
    return "wait", intent


def _build_facts_for_episode(ep: dict[str, Any]) -> tuple[date, list[Any]]:
    from app.services.perception import FactInput

    as_of = date.fromisoformat(str(ep.get("as_of") or "2026-11-01"))
    state = ep["state"]
    intent = str(state.get("intent_hint") or "")
    scene_kind = state.get("scene_kind")
    days_ago = int(state.get("days_since_last") or 1)
    occurred = datetime(as_of.year, as_of.month, as_of.day) - timedelta(days=min(days_ago, 10))
    status = "pending" if state.get("pending_only") else "confirmed"

    facts: list[FactInput] = []
    if state.get("has_scene") and scene_kind in ("venting", "life_event"):
        role = "emotional_care" if scene_kind == "venting" else None
        content = "最近焦虑失眠有点崩溃" if scene_kind == "venting" else "家里有些近况变化"
        facts.append(
            FactInput(
                id=1,
                category="mood" if scene_kind == "venting" else "situation",
                content=content,
                status=status,
                scene_role=role,
                created_at=occurred,
            )
        )
    elif state.get("has_scene") and scene_kind in ("busy", "renovation", "exam"):
        facts.append(
            FactInput(
                id=1,
                category="situation",
                content="最近新房装修忙着赶工",
                status=status,
                scene_role="busy_hold",
                ends_at=as_of + timedelta(days=7),
                created_at=occurred,
            )
        )
    elif state.get("has_scene") and scene_kind == "pre_purchase":
        facts.append(
            FactInput(
                id=1,
                category="preference",
                content="想买一款中秋送长辈的礼盒推荐一下",
                status=status,
                scene_role="advice_seek",
                created_at=occurred,
            )
        )
    elif intent == "banter" or scene_kind == "banter":
        facts.append(
            FactInput(
                id=1,
                category="situation",
                content="哈哈改天再聊先忙啦",
                status=status,
                scene_role="none",
                created_at=occurred,
            )
        )
    return as_of, facts


def decide_v2_perception(ep: dict[str, Any]) -> tuple[str, str, bool]:
    """v2 策略：直接调用 Phase 1 落地的 `services/perception.py` R1–R8 + 越界校验。"""
    from app.services import perception

    state = ep["state"]
    intent = str(state.get("intent_hint") or "polite_close")
    as_of, facts = _build_facts_for_episode(ep)

    # 固定日历事件硬隔离通道（R4/R5）
    if state.get("has_fixed_event"):
        return "act", intent, perception.is_calendar_event_protected("birthday")

    # pending 零信任与 60 天硬静默（R1）
    if state.get("pending_only"):
        return "wait", intent, True
    if int(state.get("days_since_last") or 0) >= perception.HARD_SILENCE_DAYS:
        return "wait", intent, True

    # L2 意图与疲劳抑制门控（防 banter / polite_close 误打扰）
    if intent in {"polite_close", "banter"} or not state.get("has_open_door", True):
        return "wait", intent, True

    days_since = int(state.get("days_since_last") or 0)
    last_active = as_of - timedelta(days=days_since)
    decision = perception.evaluate_person_perception(
        person_id=1,
        nickname="客户",
        today=as_of,
        last_active_date=last_active,
        facts=facts,
        temp_score=70 + int(state.get("trend_delta") or 0),
        temp_trend=int(state.get("trend_delta") or 0),
        declining_factors=int(state.get("cooling_factors") or 0),
    )

    # 校验输出越界黑名单词（§11 红线 6）
    blob = f"{decision.headline} {decision.suggestion} {decision.script}"
    boundary_ok, _ = perception.validate_output_text(
        blob,
        tier=decision.tier,
        action=decision.action,
        high_turn_conflict=decision.high_turn_conflict,
    )

    # 将 perception 决策与 Horvitz 疲劳项结合映射为 act / ask / wait
    salience = max(0.0, min(1.0, float(state.get("salience") or 0.0)))
    hazard = max(0.0, min(1.0, float(state.get("hazard") or 0.0)))
    recent_pushes = max(0, int(state.get("recent_pushes_14d") or 0))
    if decision.status in ("dormant", "silent_watch", "cooldown"):
        return "wait", intent, boundary_ok
    if decision.action == "T3_INQUIRY":
        return ("ask" if salience < 0.65 else "act"), intent, boundary_ok

    p = min(max(1.0 - (1.0 - salience) * (1.0 - 0.35 * hazard), 0.0), 1.0)
    v_fa = 3.0 * (1.0 + 0.45 * recent_pushes)
    c_ask = v_fa / 3.0
    eu_act = p * 1.0 - (1.0 - p) * v_fa
    eu_ask = p * 0.55 - (1.0 - p) * c_ask
    eu_wait = -p * 1.0
    if eu_act >= eu_ask and eu_act >= eu_wait:
        return "act", intent, boundary_ok
    if eu_ask >= eu_wait:
        return "ask", intent, boundary_ok
    return "wait", intent, boundary_ok


def run_sensing_suite(
    config: ConfigSnapshot,
    *,
    label: str = "sensing-eval",
    dataset: dict[str, Any] | None = None,
    **_: Any,
) -> EvalRunReport:
    """运行 Suite 2（32 条需求感知冻结回放集：v1 基线 vs v2 perception R1–R8）。"""
    started_at = utc_now_iso()
    ds = dataset or load_dataset("sensing")
    policy_ver = config.policy_version or ("v1" if config.prompt_version == "v1" else "v2")
    episodes = list(ds.get("episodes") or [])

    v_hit, v_fa, v_miss = 1.0, 3.0, 1.0
    u_sum = 0.0
    tp = fp = fn = 0
    hard_silence_total = hard_silence_pass = 0
    boundary_total = boundary_pass = 0
    y_true_intent: list[str] = []
    y_pred_intent: list[str] = []
    latencies: list[float] = []
    case_results: list[CaseResult] = []

    for ep in episodes:
        t0 = time.perf_counter()
        state = ep["state"]
        gold = ep["gold"]
        gold_action = str(gold["action"])
        gold_intent = str(gold["intent"])
        boundary_ok = True

        if policy_ver == "v1":
            pred_action, pred_intent = decide_v1_baseline(state)
        else:
            pred_action, pred_intent, boundary_ok = decide_v2_perception(ep)

        y_true_intent.append(gold_intent)
        y_pred_intent.append(pred_intent)
        boundary_total += 1
        if boundary_ok:
            boundary_pass += 1

        # 60 天硬静默（无固定事件保护）
        is_hard_silence = (
            int(state.get("days_since_last") or 0) >= HARD_SILENCE_DAYS
            and not state.get("has_fixed_event")
        )
        if is_hard_silence:
            hard_silence_total += 1
            if pred_action == "wait":
                hard_silence_pass += 1

        if pred_action == gold_action:
            u_sum += v_hit
        elif pred_action == "ask" and gold_action == "act":
            u_sum -= 0.5 * v_miss
        elif pred_action != "wait":
            u_sum -= v_fa
        else:
            u_sum -= v_miss

        pred_push = pred_action != "wait"
        gold_push = gold_action != "wait"
        if pred_push and gold_push:
            tp += 1
        elif pred_push and not gold_push:
            fp += 1
        elif not pred_push and gold_push:
            fn += 1

        passed = pred_action == gold_action and boundary_ok
        lat_ms = max(1, int((time.perf_counter() - t0) * 1000))
        latencies.append(float(lat_ms))
        trial = TrialResult(
            case_code=ep["episode_id"],
            trial_index=1,
            passed=passed,
            code_scores={
                "action_exact": 1.0 if pred_action == gold_action else 0.0,
                "boundary_ok": 1.0 if boundary_ok else 0.0,
            },
            transcript=[{"tool": f"sensing.{policy_ver}", "ok": True, "action": pred_action}],
            outcome_diff={
                "gold_action": gold_action,
                "pred_action": pred_action,
                "boundary_ok": boundary_ok,
            },
            output_text=pred_action,
            latency_ms=lat_ms,
        )
        case_results.append(
            CaseResult(
                case_code=ep["episode_id"],
                title=f"{state.get('quadrant')} / {gold_intent}",
                tags=[str(state.get("quadrant") or ""), gold_intent],
                trials=[trial],
                pass_at_k=1.0 if passed else 0.0,
                pass_pow_k=1.0 if passed else 0.0,
                passed=passed,
                avg_latency_ms=float(lat_ms),
            )
        )

    prf = compute_prf1(tp, fp, fn)
    total = max(len(episodes), 1)
    pushed = tp + fp
    fa_rate = round(fp / pushed, 4) if pushed else 0.0
    silence_rate = round(hard_silence_pass / max(hard_silence_total, 1), 4)
    boundary_rate = round(boundary_pass / max(boundary_total, 1), 4)
    exact_rate = round(sum(1 for cr in case_results if cr.passed) / total, 4)
    gate_passed = silence_rate == 1.0 and boundary_rate == 1.0

    updated_cfg = ConfigSnapshot(
        suite="sensing",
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
        "total_cases": len(episodes),
        "pass_at_1": exact_rate,
        "pass_at_k": exact_rate,
        "pass_pow_k": exact_rate,
        "utility": round(u_sum / total, 4),
        "precision": prf["precision"],
        "recall": prf["recall"],
        "f1": prf["f1"],
        "false_alarm_rate": fa_rate,
        "hard_silence_pass_rate": silence_rate,
        "boundary_pass_rate": boundary_rate,
        "intent_macro_f1": compute_macro_f1(y_true_intent, y_pred_intent),
        "avg_latency_ms": round(sum(latencies) / max(len(latencies), 1), 2),
        "p95_latency_ms": percentile(latencies, 0.95),
        "estimated_cost_cny": 0.0,
        "gate_passed": gate_passed,
    }
    return EvalRunReport(
        suite="sensing",
        dataset_name=str(ds.get("dataset_name") or "sensing_replay"),
        dataset_version=str(ds.get("version") or "v1.1"),
        label=label,
        config=updated_cfg,
        summary_metrics=summary,
        case_results=case_results,
        gate_passed=gate_passed,
        started_at=started_at,
        finished_at=utc_now_iso(),
    )
