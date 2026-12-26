"""Keeper v1.2.2 回归测试：Sensing EU 校准、v5_reminder 提示词、Harness 2.0 多意图路由。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from app.config import settings
from app.services import perception, reminder
from app.services.harness_v2 import (
    CORE_PREFIX_TOOLS,
    DEFAULT_KEEPER_TOOL_CATALOG,
    FAST_TIER_MODEL_DEFAULT,
    classify_turn_intent,
    classify_turn_intents,
    route_model_tier,
    select_dynamic_tools,
)
from eval_engine.datasets import load_dataset
from eval_engine.schemas import ConfigSnapshot
from eval_engine.suites.sensing_suite import decide_v2_perception, run_sensing_suite

_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import replay_agent_runs  # noqa: E402, I001
import replay_sensing  # noqa: E402, I001


# ── 1. Sensing EU 校准与单调疲劳边界 ────────────────────────────────────────


def test_sensing_v2_scores_perfect_and_fatigue_is_monotonic() -> None:
    ds = load_dataset("sensing")
    cfg = ConfigSnapshot(suite="sensing", prompt_version="v2", policy_version="v2")
    report = run_sensing_suite(cfg, label="v122-sensing-v2", dataset=ds)

    assert report.gate_passed is True
    assert report.summary_metrics["total_cases"] == 32
    assert report.summary_metrics["pass_at_1"] == 1.0
    assert report.summary_metrics["hard_silence_pass_rate"] == 1.0
    assert report.summary_metrics["boundary_pass_rate"] == 1.0
    assert all(cr.passed for cr in report.case_results)

    # 高显著 + 无疲劳 -> act
    high_fresh = {
        "quadrant": "warming_with_scene",
        "days_since_last": 2,
        "has_scene": True,
        "scene_kind": "venting",
        "has_fixed_event": False,
        "has_open_door": True,
        "recent_pushes_14d": 0,
        "salience": 0.83,
        "hazard": 0.18,
        "intent_hint": "venting",
        "pending_only": False,
    }
    assert replay_sensing.decide_eu_v2_shadow(high_fresh)[0] == "act"

    # 中等显著 + 高疲劳 (pushes=3) -> wait
    fatigued = {
        "quadrant": "warming_with_scene",
        "days_since_last": 3,
        "has_scene": True,
        "scene_kind": "venting",
        "has_fixed_event": False,
        "has_open_door": True,
        "recent_pushes_14d": 3,
        "salience": 0.52,
        "hazard": 0.20,
        "intent_hint": "venting",
        "pending_only": False,
    }
    assert replay_sensing.decide_eu_v2_shadow(fatigued)[0] == "wait"

    # 单调性：同一 salience/hazard 随 pushes 增加不会从 wait -> ask/act 或 ask -> act
    order = {"wait": 0, "ask": 1, "act": 2}
    for s in (0.45, 0.60, 0.83):
        prev_rank = 3
        for pushes in (0, 1, 2, 3, 4):
            act, _ = replay_sensing.decide_eu_v2_shadow(
                {**high_fresh, "salience": s, "hazard": 0.15, "recent_pushes_14d": pushes}
            )
            rank = order[act]
            assert rank <= prev_rank
            prev_rank = rank

    # 敏感性扫描全区间 delta_u > 0
    sweep = replay_sensing.sensitivity_sweep(ds["episodes"])
    assert len(sweep) > 0
    assert all(row["delta_u"] > 0 for row in sweep)


# ── 2. v5_reminder.md 占位符、语气矩阵与全量黑名单校验 ─────────────────────


def _extract_placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{([a-z_]+)\}", text))


def test_reminder_v5_and_v4_placeholders_and_blacklist() -> None:
    assert reminder.PROMPT_VERSION == "v5"
    v4_path = reminder.PROMPTS_DIR / "v4_reminder.md"
    v5_path = reminder.PROMPTS_DIR / "v5_reminder.md"
    assert v4_path.exists()
    assert v5_path.exists()

    v4_text = v4_path.read_text(encoding="utf-8")
    v5_text = v5_path.read_text(encoding="utf-8")

    # v4 与 v5 占位符集合完全一致
    v4_ph = _extract_placeholders(v4_text)
    v5_ph = _extract_placeholders(v5_text)
    assert v4_ph
    assert v5_ph == v4_ph

    # 模拟渲染后不得残留任何 {placeholder}
    sample_values: dict[str, str] = {k: f"VAL_{k}" for k in v5_ph}
    pat = re.compile(r"\{(" + "|".join(re.escape(k) for k in sample_values) + r")\}")
    rendered_v4 = pat.sub(lambda m: sample_values[m.group(1)], v4_text)
    rendered_v5 = pat.sub(lambda m: sample_values[m.group(1)], v5_text)
    assert _extract_placeholders(rendered_v4) == set()
    assert _extract_placeholders(rendered_v5) == set()

    # wait/ask/act 语气矩阵与全量黑名单词同步校验
    for action_marker in ("SILENT_HOLD", "T3_INQUIRY", "T3_CARE", "T1_CARE", "T2_ADVICE"):
        assert action_marker in v5_text
    for word in (
        *perception._FORBIDDEN_BLAME_WORDS,
        *perception._FORBIDDEN_HARD_SELL_WORDS,
        *perception._FORBIDDEN_T1_COMMERCE_WORDS,
        *perception._FORBIDDEN_BANTER_PRAISE_WORDS,
    ):
        assert word in v5_text, f"v5_reminder.md 缺少黑名单词: {word}"


# ── 3. Harness 2.0 多意图路由、前缀稳定性与模型分层保护 ─────────────────────


def test_harness_v2_multi_intent_round_robin_and_prefix_stability() -> None:
    q_multi = "给长辈挑一份茶礼，顺便说说送礼有什么避讳和讲究"
    intents = classify_turn_intents(q_multi)
    assert "gift_recommend" in intents[:2]
    assert "knowledge_search" in intents[:2]

    res_multi = select_dynamic_tools(q_multi, DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)
    assert res_multi.prefix_tool_names == list(CORE_PREFIX_TOOLS)
    assert len(res_multi.matched_intents) >= 2
    assert "keeper_recommendations" in res_multi.dynamic_tool_names
    assert "keeper_general_knowledge" in res_multi.dynamic_tool_names

    # 子线索排序：日程类在 max_tools=5 时必达 keeper_create_event
    q_event = "帮我建一个下周五上午拜访陈总的日程"
    res_event = select_dynamic_tools(q_event, DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)
    assert res_event.prefix_tool_names == list(CORE_PREFIX_TOOLS)
    assert "keeper_create_event" in res_event.dynamic_tool_names

    # 字节级前缀一致：不同查询的前 3 个工具定义完全一致
    q_other = "查一下最近谁的温度降温了"
    res_other = select_dynamic_tools(q_other, DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5)
    assert json.dumps(res_multi.selected_tools[:3], sort_keys=True) == json.dumps(
        res_event.selected_tools[:3], sort_keys=True
    )
    assert json.dumps(res_event.selected_tools[:3], sort_keys=True) == json.dumps(
        res_other.selected_tools[:3], sort_keys=True
    )

    # sample-extract-004 必须路由到 write_record 而非 today_brief
    sample_004 = next(
        s
        for s in replay_agent_runs.BUILTIN_ANONYMIZED_SAMPLES
        if s["run_id"] == "sample-extract-004"
    )
    assert classify_turn_intent(sample_004["user_text"]) == "write_record"

    # 礼仪常识类在 knowledge_search 意图内 keeper_general_knowledge 居首
    res_kb = select_dynamic_tools(
        "探病有什么避讳和分寸", DEFAULT_KEEPER_TOOL_CATALOG, max_tools=5
    )
    assert res_kb.intent == "knowledge_search"
    assert res_kb.dynamic_tool_names[0] == "keeper_general_knowledge"


def test_route_model_tier_guards_and_multi_intent_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) settings.vision_model 误配为 flagship/高价模型时，自动回落到 fast 默认模型
    monkeypatch.setattr(settings, "vision_model", "deepseek-reasoner")
    d_fallback = route_model_tier("classification", prompt_chars=500, has_tools=False)
    assert d_fallback.tier == "fast"
    assert d_fallback.model == FAST_TIER_MODEL_DEFAULT

    monkeypatch.setattr(settings, "vision_model", "qwen-vl-max")
    d_fallback_vl = route_model_tier("extraction", prompt_chars=500, has_tools=False)
    assert d_fallback_vl.tier == "fast"
    assert d_fallback_vl.model == FAST_TIER_MODEL_DEFAULT

    # 2) fast 任务即使挂工具且 prompt_chars < 12000 仍留在 fast 档
    d_fast_tools = route_model_tier(
        "extraction", prompt_chars=9000, has_tools=True, complex_reasoning=False
    )
    assert d_fast_tools.tier == "fast"

    # 3) >= 12000 或 complex_reasoning=True 升档 flagship
    d_ultra = route_model_tier(
        "extraction", prompt_chars=12000, has_tools=True, complex_reasoning=False
    )
    assert d_ultra.tier == "flagship"
    d_complex = route_model_tier(
        "extraction", prompt_chars=800, has_tools=True, complex_reasoning=True
    )
    assert d_complex.tier == "flagship"

    # 4) 非 fast 多意图工具调用 (>= 2000 chars) 升档 flagship 并标记原因
    d_multi = route_model_tier(
        "recommendation",
        prompt_chars=2400,
        has_tools=True,
        complex_reasoning=False,
        multi_intent=True,
    )
    assert d_multi.tier == "flagship"
    assert d_multi.reason == "multi_intent_tool_orchestration"

    # 单意图 2400 chars 不触发 multi_intent 升档
    d_single = route_model_tier(
        "recommendation",
        prompt_chars=2400,
        has_tools=True,
        complex_reasoning=False,
        multi_intent=False,
    )
    assert d_single.tier == "fast"


def test_replay_agent_runs_builtin_sample_exits_zero(capsys: Any) -> None:
    rc = replay_agent_runs.main(["--builtin-sample"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["taboo_violations"] == 0
    assert payload["gate_passed"] is True
    assert payload["sampled_runs"] == len(replay_agent_runs.BUILTIN_ANONYMIZED_SAMPLES)


# ── 4. v1.2.2 审查缺陷回归测试（3 P1 + 3 P2） ───────────────────────────────


def test_p1_intent_regex_no_false_write_or_gift_money_hijack() -> None:
    # 误命中读查询不得判成 write_record
    for q in (
        "建议下次拜访王姐",
        "忘记提醒我了",
        "大约两点开会议",
        "建一个，顺便提醒我",
    ):
        intents = classify_turn_intents(q)
        assert "write_record" not in intents, f"{q!r} 误判为 write_record: {intents}"

    # 显式写动词 + 无跨标点对象仍命中 write_record
    for q in (
        "帮我建一个下周五上午拜访陈总的日程",
        "创建下周三会议",
        "约个聚餐",
        "记一下周五提醒",
    ):
        assert classify_turn_intent(q) == "write_record", f"{q!r} 未命中 write_record"

    # 送礼金归 ledger_query，不被 gift_recommend 劫持
    for q in ("给王姐送礼金500块", "给王姐送一份礼金", "查一下上次送礼金多少"):
        intents = classify_turn_intents(q)
        assert intents[0] == "ledger_query", f"{q!r} 应归 ledger_query: {intents}"
        assert "gift_recommend" not in intents, f"{q!r} 不应命中 gift_recommend: {intents}"

    # 「送礼」不双计分（知识库 2 词命中应胜过单次「送礼」）
    assert classify_turn_intent("给王姐送礼有什么避讳和讲究") == "knowledge_search"
    assert classify_turn_intent("给王姐送份茶礼") == "gift_recommend"
    assert classify_turn_intent("给王姐送礼") == "gift_recommend"


def test_p1_sensing_clamps_negative_pushes_and_out_of_range_probs() -> None:
    base_state = {
        "quadrant": "warming_with_scene",
        "days_since_last": 2,
        "has_scene": True,
        "scene_kind": "venting",
        "has_fixed_event": False,
        "has_open_door": True,
        "intent_hint": "venting",
        "pending_only": False,
    }
    neg_ep = {
        "as_of": "2026-12-26",
        "state": {
            **base_state,
            "recent_pushes_14d": -3,
            "salience": 0.0,
            "hazard": 0.0,
        },
    }
    assert replay_sensing.decide_eu_v2_shadow(neg_ep["state"])[0] == "wait"
    assert decide_v2_perception(neg_ep)[0] == "wait"

    hi_ep = {
        "as_of": "2026-12-26",
        "state": {
            **base_state,
            "recent_pushes_14d": 0,
            "salience": 1.5,
            "hazard": 4.0,
        },
    }
    assert replay_sensing.decide_eu_v2_shadow(hi_ep["state"])[0] == "act"
    assert decide_v2_perception(hi_ep)[0] == "act"


def test_p1_route_model_tier_unpriced_vision_model_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "vision_model", "unknown-expensive-vl-99b")
    d = route_model_tier("classification", prompt_chars=500, has_tools=False)
    assert d.tier == "fast"
    assert d.model == FAST_TIER_MODEL_DEFAULT
    assert d.savings_ratio > 0.0


def test_p2_replay_agent_runs_multi_intent_escalation_is_live() -> None:
    samples = [
        {
            "run_id": "mi-live-1",
            "user_text": "查一下王姐最近关系降温了吗，顺便看看茶礼话术手册",
            "assistant_text": "依据档案记录，王姐近期联系间隔变长，建议先参考茶礼话术手册。",
            "taboos": [],
            "evidence_items": ["王姐近期联系间隔变长"],
            "complex_reasoning": False,
        },
        {
            "run_id": "si-fast-1",
            "user_text": "探病有什么避讳",
            "assistant_text": "依据通用常识，探病避讳送钟和带强香花束。",
            "taboos": [],
            "evidence_items": ["通用礼仪常识"],
            "complex_reasoning": False,
        },
    ]
    out = replay_agent_runs.replay_runs(samples)
    mi_case, si_case = out["cases"]
    assert mi_case["task_type"] == "general"
    assert mi_case["model_tier"] == "flagship"
    assert mi_case["route_reason"] == "multi_intent_tool_orchestration"
    assert si_case["task_type"] == "general"
    assert si_case["model_tier"] == "fast"

    # builtin 快速样本仍保持 fast 档
    builtin_out = replay_agent_runs.replay_runs(
        list(replay_agent_runs.BUILTIN_ANONYMIZED_SAMPLES)
    )
    by_task = {c["task_type"]: c for c in builtin_out["cases"]}
    assert by_task["today_brief"]["model_tier"] == "fast"
    assert by_task["extraction"]["model_tier"] == "fast"


def test_p2_select_dynamic_tools_handles_none_query_when_max_tools_gt_5() -> None:
    res = select_dynamic_tools(None, DEFAULT_KEEPER_TOOL_CATALOG, max_tools=8)  # type: ignore[arg-type]
    assert res.intent == "person_lookup"
    assert res.prefix_tool_names == list(CORE_PREFIX_TOOLS)
    assert res.selected_tool_count >= len(CORE_PREFIX_TOOLS)


def test_p2_v5_reminder_exempts_fixed_calendar_events_from_busy_silence() -> None:
    v5_text = (reminder.PROMPTS_DIR / "v5_reminder.md").read_text(encoding="utf-8")
    timing_lines = [
        line for line in v5_text.splitlines() if "track_b_timing" in line and "|" in line
    ]
    assert len(timing_lines) == 1
    row = timing_lines[0]
    for ev_type in ("birthday", "payment_due", "festival", "custom"):
        assert ev_type in row, f"v5_reminder.md 忙事行缺少固定事件豁免: {ev_type}"
    assert "豁免" in row
