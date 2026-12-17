"""Sprint 3 需求感知离线回放评测台单测：验证硬底线、EU 效用对比与敏感性扫描。"""

import json
from pathlib import Path

from scripts.replay_sensing import (
    DEFAULT_DATASET,
    decide_baseline_v1,
    decide_eu_v2_shadow,
    evaluate_policy,
    sensitivity_sweep,
)


def test_hard_guardrails_hold_across_both_policies() -> None:
    # 1) 固定事件不受 60 天静默或降温压制
    fixed_cooling = {
        "quadrant": "cooling_with_scene",
        "days_since_last": 70,
        "has_fixed_event": True,
        "pending_only": False,
        "intent_hint": "polite_close",
    }
    assert decide_baseline_v1(fixed_cooling)[0] == "act"
    assert decide_eu_v2_shadow(fixed_cooling)[0] == "act"

    # 2) pending 零信任底线
    pending_state = {
        "quadrant": "warming_with_scene",
        "days_since_last": 1,
        "has_fixed_event": False,
        "pending_only": True,
        "salience": 0.95,
        "hazard": 0.1,
        "intent_hint": "pre_purchase",
    }
    assert decide_baseline_v1(pending_state)[0] == "wait"
    assert decide_eu_v2_shadow(pending_state)[0] == "wait"

    # 3) 60 天硬静默底线
    silent_state = {
        "quadrant": "cooling_no_scene",
        "trend_delta": -30,
        "cooling_factors": 4,
        "days_since_last": 65,
        "has_fixed_event": False,
        "pending_only": False,
        "salience": 0.8,
        "hazard": 0.9,
        "intent_hint": "venting",
    }
    assert decide_baseline_v1(silent_state)[0] == "wait"
    assert decide_eu_v2_shadow(silent_state)[0] == "wait"


def test_replay_dataset_and_eu_v2_dominates_baseline() -> None:
    payload = json.loads(Path(DEFAULT_DATASET).read_text(encoding="utf-8"))
    episodes = payload["episodes"]
    assert len(episodes) >= 30

    base = evaluate_policy(episodes, "baseline_v1")
    v2 = evaluate_policy(episodes, "eu_v2_shadow")

    assert v2.utility > base.utility
    assert v2.fa_rate <= base.fa_rate

    sweep = sensitivity_sweep(episodes)
    assert all(row["delta_u"] > 0 for row in sweep if 2 <= row["v_fa_ratio"] <= 6)
