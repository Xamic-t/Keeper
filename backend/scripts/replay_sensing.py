"""需求感知 v2 离线回放评测台（docs/技术架构/需求感知算法升级方案.md B2）。

不碰任何线上提醒发送路径（D-36～D-39 未拍板前只做离线影子评测），
在冻结回放集上对比：
  1) `baseline_v1`：现行 2×2 四格 + R1–R8 规则基线
  2) `eu_v2_shadow`：Horvitz 期望效用打分器 EU(act/ask/wait) + 14 天疲劳项 + 意图分流

用法：
  cd backend && uv run python scripts/replay_sensing.py
  cd backend && uv run python scripts/replay_sensing.py --json-out /tmp/sensing_eval.json
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

DEFAULT_DATASET = Path(__file__).resolve().parents[1] / "data" / "sensing_replay_dataset.json"

# 业务底线常量（docs/产品设计/需求感知方案.md R1 / R4）
HARD_SILENCE_DAYS = 60
COOLING_DELTA_THRESHOLD = -20
COOLING_MIN_FACTORS = 3


@dataclass(slots=True)
class ReplayMetrics:
    algo_version: str
    episodes: int
    utility: float
    fa_rate: float
    mn_rate: float
    timely: int
    premature: int
    belated: int
    inaction: int
    intent_macro_f1: float


def decide_baseline_v1(state: dict[str, Any]) -> tuple[str, str]:
    """现行 2×2 + R1/R4 硬规则基线（不区分 banter/polite_close 细粒度与 ask 轻确认）。"""
    intent = str(state.get("intent_hint") or "polite_close")
    # 固定日历事件（生日/结款/节日）受 R4 硬保护，绝不被 60 天静默或降温压制
    if state.get("has_fixed_event"):
        return "act", intent
    # pending 零信任底线
    if state.get("pending_only"):
        return "wait", intent
    # R1：60 天硬静默底线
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


def decide_eu_v2_shadow(
    state: dict[str, Any],
    *,
    v_hit: float = 1.0,
    v_fa0: float = 3.0,
    v_miss: float = 1.0,
    v_ask: float = 0.55,
    c_ask: float | None = None,
    fatigue_gamma: float = 0.45,
) -> tuple[str, str]:
    """Horvitz 期望效用影子打分器 EU(act/ask/wait) + 疲劳衰减 + I1/I2 意图抑制。"""
    intent = str(state.get("intent_hint") or "polite_close")
    # 业务底线不变：固定事件保护 / pending 零信任 / 60 天硬静默
    if state.get("has_fixed_event"):
        return "act", intent
    if state.get("pending_only"):
        return "wait", intent
    if int(state.get("days_since_last") or 0) >= HARD_SILENCE_DAYS:
        return "wait", intent

    # L2 意图门控：I1 敷衍关门 / I2 拉扯玩笑 → 不触发主动推送
    if intent in {"polite_close", "banter"} or not state.get("has_open_door", True):
        return "wait", intent
    if state.get("quadrant") == "cooling_with_scene":
        return "wait", intent

    salience = max(0.0, min(1.0, float(state.get("salience") or 0.0)))
    hazard = max(0.0, min(1.0, float(state.get("hazard") or 0.0)))
    recent_pushes = max(0, int(state.get("recent_pushes_14d") or 0))

    # 联合后验概率 p = P(此刻该管 | L1, L2)：
    # 活跃场景（salience 高）与沉底风险（hazard 高）是两条正交驱动，用 noisy-OR 融合，
    # 避免把「活跃客户低沉底风险」误算成低需求。
    p = min(max(1.0 - (1.0 - salience) * (1.0 - 0.35 * hazard), 0.0), 1.0)
    v_fa = v_fa0 * (1.0 + fatigue_gamma * recent_pushes)
    effective_c_ask = (v_fa / 3.0) if c_ask is None else c_ask

    eu_act = p * v_hit - (1.0 - p) * v_fa
    eu_ask = p * v_ask - (1.0 - p) * effective_c_ask
    eu_wait = -p * v_miss

    if eu_act >= eu_ask and eu_act >= eu_wait:
        return "act", intent
    if eu_ask >= eu_wait:
        return "ask", intent
    return "wait", intent


def _macro_f1(y_true: list[str], y_pred: list[str]) -> float:
    labels = sorted(set(y_true) | set(y_pred))
    if not labels:
        return 1.0
    scores: list[float] = []
    for label in labels:
        tp = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t == label and p == label)
        fp = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t != label and p == label)
        fn = sum(1 for t, p in zip(y_true, y_pred, strict=True) if t == label and p != label)
        denom = 2 * tp + fp + fn
        scores.append((2 * tp / denom) if denom else 1.0)
    return round(sum(scores) / len(scores), 4)


def evaluate_policy(
    episodes: list[dict[str, Any]],
    algo_version: str,
    *,
    v_hit: float = 1.0,
    v_fa: float = 3.0,
    v_miss: float = 1.0,
) -> ReplayMetrics:
    total = len(episodes)
    if total == 0:
        return ReplayMetrics(algo_version, 0, 0.0, 0.0, 0.0, 0, 0, 0, 0, 0.0)

    u_sum = 0.0
    pushed = 0
    false_alarms = 0
    should_act = 0
    missed = 0
    timely = premature = belated = inaction = 0
    y_true_intent: list[str] = []
    y_pred_intent: list[str] = []

    for ep in episodes:
        state = ep["state"]
        gold = ep["gold"]
        gold_action = str(gold["action"])
        gold_intent = str(gold["intent"])

        if algo_version == "baseline_v1":
            pred_action, pred_intent = decide_baseline_v1(state)
        else:
            pred_action, pred_intent = decide_eu_v2_shadow(state)

        y_true_intent.append(gold_intent)
        y_pred_intent.append(pred_intent)

        if pred_action == gold_action:
            u_sum += v_hit
            timely += 1
        elif pred_action == "ask" and gold_action == "act":
            # 轻确认替代直推：保守但非误打扰，记轻微延迟/不足代价
            u_sum -= 0.5 * v_miss
            belated += 1
        elif pred_action != "wait":
            # 误推（wait→act/ask 或 ask→act 过度主动）
            u_sum -= v_fa
            premature += 1
        else:
            # 漏判（应动未动）
            u_sum -= v_miss
            if gold_action == "ask":
                belated += 1
            else:
                inaction += 1

        if pred_action != "wait":
            pushed += 1
            if gold_action == "wait":
                false_alarms += 1
        if gold_action != "wait":
            should_act += 1
            if pred_action == "wait":
                missed += 1

    return ReplayMetrics(
        algo_version=algo_version,
        episodes=total,
        utility=round(u_sum / total, 4),
        fa_rate=round(false_alarms / pushed, 4) if pushed else 0.0,
        mn_rate=round(missed / should_act, 4) if should_act else 0.0,
        timely=timely,
        premature=premature,
        belated=belated,
        inaction=inaction,
        intent_macro_f1=_macro_f1(y_true_intent, y_pred_intent),
    )


def sensitivity_sweep(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """V_fa / V_miss 从 1 扫到 10，验证结论稳健区间。"""
    rows: list[dict[str, Any]] = []
    for ratio in (1, 2, 3, 4, 6, 8, 10):
        b = evaluate_policy(episodes, "baseline_v1", v_fa=float(ratio), v_miss=1.0)
        v2 = evaluate_policy(episodes, "eu_v2_shadow", v_fa=float(ratio), v_miss=1.0)
        rows.append(
            {
                "v_fa_ratio": ratio,
                "baseline_u": b.utility,
                "eu_v2_u": v2.utility,
                "delta_u": round(v2.utility - b.utility, 4),
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Keeper 需求感知 v2 离线回放评测台")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    payload = json.loads(args.dataset.read_text(encoding="utf-8"))
    episodes = list(payload.get("episodes") or [])

    m_base = evaluate_policy(episodes, "baseline_v1")
    m_v2 = evaluate_policy(episodes, "eu_v2_shadow")
    sweep = sensitivity_sweep(episodes)

    print(f"\n=== Keeper 需求感知离线回放评测（episodes={len(episodes)}, V_fa:V_miss=3:1）===")
    print(f"{'指标':<18}{'baseline_v1':>14}{'eu_v2_shadow':>14}{'变化':>12}")
    print("-" * 58)
    print(
        f"{'主效用 U':<18}{m_base.utility:>14.4f}{m_v2.utility:>14.4f}"
        f"{m_v2.utility - m_base.utility:>+12.4f}"
    )
    print(
        f"{'误打扰率 FA':<18}{m_base.fa_rate * 100:>13.1f}%{m_v2.fa_rate * 100:>13.1f}%"
        f"{(m_v2.fa_rate - m_base.fa_rate) * 100:>+11.1f}%"
    )
    print(
        f"{'漏报率 MN':<18}{m_base.mn_rate * 100:>13.1f}%{m_v2.mn_rate * 100:>13.1f}%"
        f"{(m_v2.mn_rate - m_base.mn_rate) * 100:>+11.1f}%"
    )
    print(
        f"{'Timing(T/P/B/I)':<18}"
        f"{f'{m_base.timely}/{m_base.premature}/{m_base.belated}/{m_base.inaction}':>14}"
        f"{f'{m_v2.timely}/{m_v2.premature}/{m_v2.belated}/{m_v2.inaction}':>14}"
    )
    print(f"{'意图 macro-F1':<18}{m_base.intent_macro_f1:>14.4f}{m_v2.intent_macro_f1:>14.4f}")

    print("\n--- 敏感性扫描（V_fa / V_miss = 1..10）---")
    for row in sweep:
        print(
            f"ratio={row['v_fa_ratio']:>2}  baseline_u={row['baseline_u']:>7.4f}  "
            f"eu_v2_u={row['eu_v2_u']:>7.4f}  delta={row['delta_u']:>+7.4f}"
        )

    if args.json_out is not None:
        args.json_out.write_text(
            json.dumps(
                {
                    "baseline_v1": asdict(m_base),
                    "eu_v2_shadow": asdict(m_v2),
                    "sensitivity_sweep": sweep,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
