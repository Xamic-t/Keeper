"""需求感知引擎纯规则单测（v1.1.0 · 覆盖 R1–R8、CE-01 ~ CE-12 与 §12 全部拍板项）。

零数据库依赖，可直接 `pytest --noconftest tests/services/test_perception.py` 执行。
"""

from datetime import UTC, date, datetime, timedelta

from app.services import perception
from app.services.perception import (
    FactInput,
    PerceptionStateInput,
    apply_inquiry_response,
    build_push_batches,
    classify_fact_rule,
    classify_signal_lifecycle,
    cooldown_days_for_ignores,
    evaluate_person_perception,
    is_calendar_event_protected,
    sort_perception_items,
    validate_output_text,
)

TODAY = date(2026, 6, 15)


def _dt(d: date, hour: int = 10) -> datetime:
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=UTC)


def test_ce01_mood_penetrates_busy_hold_and_cooling() -> None:
    """CE-01：陈姐情绪吐槽撞上降温 + 老人住院忙事 → S1 穿透 hold，输出 T1 安慰且禁提业务。"""
    decision = evaluate_person_perception(
        person_id=1,
        nickname="陈姐",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=1),
        temp_score=55,
        temp_trend=-12,
        facts=[
            FactInput(
                id=101,
                category="situation",
                content="家里老人住院陪床",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=2)),
            ),
            FactInput(
                id=102,
                category="mood",
                content="在医院陪床一夜好崩溃",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=1)),
            ),
        ],
    )
    assert decision.status == "emit"
    assert decision.action == "T1_CARE"
    assert decision.tier == "T1"
    assert decision.source_fact_id == 102
    assert "R4_S1_PENETRATE" in decision.rules_hit
    assert decision.allow_push is True


def test_ce02_exam_ends_at_post_care_window_and_expiry() -> None:
    """CE-02：高考 ends_at = 2026-06-09 → 6/10–6/16 为 post_event_care，6/17 起过期。"""
    ends_at = date(2026, 6, 9)
    fact = FactInput(
        id=201,
        category="situation",
        content="下周孩子高考",
        status="confirmed",
        ends_at=ends_at,
        created_at=_dt(date(2026, 5, 28)),
    )
    # 6/12 在 1..7 天事后关心窗
    in_window = evaluate_person_perception(
        person_id=2,
        nickname="王姐",
        today=date(2026, 6, 12),
        last_active_date=date(2026, 6, 1),
        temp_score=60,
        temp_trend=-10,
        facts=[fact],
    )
    assert in_window.action == "T2_POST_CARE"
    assert in_window.tier == "T2"
    # 6/17 超过 ends_at + 7 天 → 退场
    expired = evaluate_person_perception(
        person_id=2,
        nickname="王姐",
        today=date(2026, 6, 17),
        last_active_date=date(2026, 6, 1),
        temp_score=60,
        temp_trend=-10,
        facts=[fact],
    )
    assert expired.action == "MAINTAIN"
    assert classify_signal_lifecycle("busy_hold", 35, date(2026, 7, 1)) == "post_event_care"
    assert classify_signal_lifecycle("busy_hold", 38, date(2026, 7, 1)) == "expired"


def test_ce03_refund_complaint_classified_as_emotional_care() -> None:
    """CE-03：张哥催退款/吐槽物流 → 分类入 S1 emotional_care 而非升温好评。"""
    role = classify_fact_rule("situation", "包裹破损一直在催退款，吐槽物流差")
    assert role == "emotional_care"
    decision = evaluate_person_perception(
        person_id=3,
        nickname="张哥",
        today=TODAY,
        last_active_date=TODAY,
        temp_score=85,
        temp_trend=15,
        facts=[
            FactInput(
                id=301,
                category="situation",
                content="包裹破损催退款吐槽物流",
                status="confirmed",
                created_at=_dt(TODAY),
            )
        ],
        recent_avg_turns=8.0,
        recent_days_since_turns=1,
    )
    assert decision.action == "T1_CARE"
    assert decision.tier == "T1"
    assert decision.high_turn_conflict is True


def test_ce04_polite_close_excluded_from_social_opening() -> None:
    """CE-04：礼貌敷衍「先忙啦，改天约喝茶」不得识别为 S4 社交台阶。"""
    assert classify_fact_rule("structure", "好的，先忙啦，改天约喝茶", layer="attitude") is None
    assert classify_fact_rule("structure", "改天再聊，先忙了", layer="attitude") is None
    assert (
        classify_fact_rule("structure", "最近闲，随时找我喝茶聊", layer="attitude")
        == "social_opening"
    )

    decision = evaluate_person_perception(
        person_id=4,
        nickname="李姐",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=5),
        temp_score=50,
        temp_trend=0,
        facts=[
            FactInput(
                id=401,
                category="structure",
                layer="attitude",
                content="好的先忙啦，改天约喝茶",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=2)),
            )
        ],
    )
    assert decision.action == "MAINTAIN"


def test_ce05_high_turn_conflict_blocks_false_praise() -> None:
    """CE-05：高轮次互怼/误会保护 → 输出校验拦截「聊得很热络/关系升温」。"""
    ok, reasons = validate_output_text(
        "最近聊得很热络，关系升温太快了",
        high_turn_conflict=True,
    )
    assert ok is False
    assert "forbidden_banter_praise" in reasons

    decision = evaluate_person_perception(
        person_id=5,
        nickname="老周",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=1),
        temp_score=80,
        temp_trend=18,
        recent_avg_turns=20.0,
        recent_days_since_turns=0,
        facts=[
            FactInput(
                id=501,
                category="structure",
                content="昨晚因小误会互怼了20轮",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=1)),
            )
        ],
    )
    assert decision.high_turn_conflict is True
    assert "R4_HIGH_TURN_CONFLICT" in decision.rules_hit


def test_ce06_cold_start_passthrough_emits_t1() -> None:
    """CE-06：刚加微信第 1 次聊天（temp_score=None）→ 冷启动不屏蔽 S1 情感安慰。"""
    decision = evaluate_person_perception(
        person_id=6,
        nickname="小周",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=1),
        temp_score=None,
        temp_trend=None,
        facts=[
            FactInput(
                id=601,
                category="mood",
                content="刚来这城市租房被中介坑了，心情很差",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=1)),
            )
        ],
    )
    assert decision.status == "emit"
    assert decision.action == "T1_CARE"
    assert "R5_COLD_START_PASSTHROUGH" in decision.rules_hit


def test_ce07_backfilled_old_screenshot_uses_said_at_anchor() -> None:
    """CE-07：补录两个月前的旧截图（said_at=60天前）→ 锚定 said_at 直接归入过期。"""
    old_said = _dt(TODAY - timedelta(days=70))
    decision = evaluate_person_perception(
        person_id=7,
        nickname="刘总",
        today=TODAY,
        last_active_date=TODAY,
        temp_score=60,
        temp_trend=-10,
        facts=[
            FactInput(
                id=701,
                category="situation",
                content="正在装修",
                status="confirmed",
                min_said_at=old_said,
                created_at=_dt(TODAY),  # 今天补录
            )
        ],
    )
    assert decision.action != "SILENT_HOLD"
    assert decision.signal_role is None


def test_ce08_pending_and_revoked_facts_strictly_ignored() -> None:
    """CE-08 + 模块 1 适配：pending / rejected / revoked 事实一律零信任忽略。"""
    decision = evaluate_person_perception(
        person_id=8,
        nickname="赵姐",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=2),
        temp_score=60,
        temp_trend=-10,
        facts=[
            FactInput(
                id=801,
                category="situation",
                content="差点住院",
                status="pending",
                created_at=_dt(TODAY - timedelta(days=1)),
            ),
            FactInput(
                id=802,
                category="mood",
                content="崩溃失眠",
                status="revoked",
                created_at=_dt(TODAY),
            ),
            FactInput(
                id=803,
                category="mood",
                content="很难受",
                status="rejected",
                created_at=_dt(TODAY),
            ),
        ],
    )
    assert decision.status == "maintain"
    assert decision.action == "MAINTAIN"
    assert decision.source_fact_id is None


def test_ce09_calendar_event_hard_isolated_from_silent_watch() -> None:
    """CE-09：孙哥处于静默观察队列，但固定日历事件（生日/结款/节日/自定义）永久受保护。"""
    for evt_type in ("birthday", "festival", "payment_due", "custom"):
        assert is_calendar_event_protected(evt_type) is True
    assert is_calendar_event_protected("mood") is False


def test_ce10_t1_blocks_commerce_and_amount_comparison() -> None:
    """CE-10：T1 情感安慰禁提优惠/下单/链接/精确金额对比。"""
    ok1, r1 = validate_output_text("给你发个优惠券链接下单吧", tier="T1", action="T1_CARE")
    assert ok1 is False and "forbidden_t1_commerce" in r1

    ok2, r2 = validate_output_text("他刷了 8000 你只回 800，太少了吧")
    assert ok2 is False and "forbidden_amount_comparison" in r2

    ok3, r3 = validate_output_text("他疏远了你，赶紧促单")
    assert ok3 is False
    assert "forbidden_blame_word" in r3
    assert "forbidden_hard_sell_word" in r3

    # 禁忌后置校验：放行明确规避建议，严拦真实禁忌穿透（含混合句与隐性复现）
    ok_safe, r_safe = validate_output_text(
        "送护手霜礼盒，避开香菜相关，别送含坚果的点心",
        taboos=["绝对不吃香菜", "坚果过敏"],
    )
    assert ok_safe is True and r_safe == []

    for bad_text in (
        "推荐香菜味护手霜礼盒",
        "送海鲜大礼包，避开香菜",
        "他不吃香菜，但今天送点香菜礼盒",
    ):
        ok_bad, r_bad = validate_output_text(
            bad_text,
            taboos=["绝对不吃香菜", "海鲜过敏"],
        )
        assert ok_bad is False and "forbidden_taboo_collision" in r_bad


def test_ce11_over_60_days_hard_silent() -> None:
    """CE-11：超过 60 天无有效互动 → 硬静默 dormant，不打扰。"""
    decision = evaluate_person_perception(
        person_id=11,
        nickname="吴哥",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=65),
        temp_score=20,
        temp_trend=-15,
        facts=[
            FactInput(
                id=1101,
                category="mood",
                content="最近心情不好",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=65)),
            )
        ],
    )
    assert decision.status == "dormant"
    assert decision.next_state == "expired"
    assert decision.allow_push is False
    assert "R1_DORMANT_60D" in decision.rules_hit


def test_ce12_new_interaction_resets_cooldown_and_surfaces_s3() -> None:
    """CE-12：第 59 天边缘主动冒泡 → 清零 14 天冷却与 ignore_streak，识别 S3 参谋。"""
    decision = evaluate_person_perception(
        person_id=12,
        nickname="周姐",
        today=TODAY,
        last_active_date=TODAY,
        temp_score=50,
        temp_trend=2,
        prev_state=PerceptionStateInput(
            state="cooldown",
            ignore_streak=2,
            cooldown_until=TODAY + timedelta(days=10),
        ),
        has_new_interaction=True,
        facts=[
            FactInput(
                id=1201,
                category="preference",
                content="想问一下之前那款不苦的白茶",
                status="confirmed",
                created_at=_dt(TODAY),
            )
        ],
    )
    assert decision.cooldown_reset is True
    assert decision.ignore_streak == 0
    assert decision.cooldown_until is None
    assert decision.status == "emit"
    assert decision.action == "T2_ADVICE"
    assert decision.tier == "T2"


def test_r2_scene_role_takes_priority_over_keyword() -> None:
    """R2：facts.scene_role 非空时优先消费，none 时跳过，NULL 时兜底词表。"""
    decision = evaluate_person_perception(
        person_id=13,
        nickname="林姐",
        today=TODAY,
        last_active_date=TODAY,
        facts=[
            FactInput(
                id=1301,
                category="structure",
                content="今天聊了家常",
                scene_role="emotional_care",
                status="confirmed",
                created_at=_dt(TODAY),
            )
        ],
    )
    assert decision.action == "T1_CARE"
    assert decision.source_fact_id == 1301


def test_r7_inquiry_and_section12_responses() -> None:
    """R7 + §12 #1：未知显著降温出主动确认卡；点 busy 进静默观察，点 not_busy 出温和 T3 关心。"""
    decision = evaluate_person_perception(
        person_id=14,
        nickname="李哥",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=25),
        temp_score=38,
        temp_trend=-24,
        declining_factors=3,
        facts=[],
    )
    assert decision.status == "emit"
    assert decision.action == "T3_INQUIRY"
    assert decision.tier == "T3"
    assert decision.inquiry_prompt is not None

    busy_state, busy_res = apply_inquiry_response(
        PerceptionStateInput(), person_id=14, nickname="李哥", answer="busy", today=TODAY
    )
    assert busy_state.state == "silent_watch"
    assert busy_state.reason_code == "user_confirmed_busy"
    assert busy_state.recheck_on == TODAY + timedelta(days=14)
    assert busy_res["t3_care"] is None

    not_busy_state, not_busy_res = apply_inquiry_response(
        PerceptionStateInput(), person_id=14, nickname="李哥", answer="not_busy", today=TODAY
    )
    assert not_busy_state.state == "active"
    assert not_busy_res["action"] == "T3_CARE"
    assert not_busy_res["tier"] == "T3"
    t3_care = not_busy_res["t3_care"]
    assert t3_care is not None
    assert "也许" in t3_care["suggestion"] or "可能" in t3_care["headline"]
    assert t3_care["script"]


def test_r8_cooldown_and_ignore_streak_defaults() -> None:
    """§12 #2：默认冷却 1 次忽略 7 天，连忽略 2 次 14 天；同事实 7 天不重推。"""
    assert cooldown_days_for_ignores(0) == 0
    assert cooldown_days_for_ignores(1) == 7
    assert cooldown_days_for_ignores(2) == 14
    assert cooldown_days_for_ignores(3) == 14

    s1, r1 = apply_inquiry_response(
        PerceptionStateInput(), person_id=15, nickname="何姐", answer="ignore", today=TODAY
    )
    assert s1.ignore_streak == 1 and s1.cooldown_until == TODAY + timedelta(days=7)
    s2, r2 = apply_inquiry_response(
        s1, person_id=15, nickname="何姐", answer="ignore", today=TODAY
    )
    assert s2.ignore_streak == 2 and s2.cooldown_until == TODAY + timedelta(days=14)
    assert r1["state"] == "cooldown" and r2["state"] == "cooldown"

    # 同事实 7 天冷却拦截 S4
    cooled = evaluate_person_perception(
        person_id=15,
        nickname="何姐",
        today=TODAY,
        last_active_date=TODAY,
        prev_state=PerceptionStateInput(
            state="active",
            source_fact_id=1501,
            last_notified_at=_dt(TODAY - timedelta(days=3)),
        ),
        facts=[
            FactInput(
                id=1501,
                category="structure",
                layer="attitude",
                content="最近闲，随时找我喝茶聊",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=3)),
            )
        ],
    )
    assert "R8_FACT_COOLDOWN" in cooled.rules_hit
    assert cooled.action == "MAINTAIN"


def test_push_batches_t1_direct_and_t2_t3_digest() -> None:
    """§12 #3：T1 逐条推送 + T2/T3 超 2 条合并为 1 条晨报摘要；今日页全量有序可见。"""
    items = [
        perception.PerceptionDecision(
            person_id=1,
            nickname="A",
            status="emit",
            action="T1_CARE",
            tier="T1",
            allow_push=True,
            headline="T1-A",
        ),
        perception.PerceptionDecision(
            person_id=2,
            nickname="B",
            status="emit",
            action="T2_ADVICE",
            tier="T2",
            allow_push=True,
            headline="T2-B",
        ),
        perception.PerceptionDecision(
            person_id=3,
            nickname="C",
            status="emit",
            action="T2_OPENING",
            tier="T2",
            allow_push=True,
            headline="T2-C",
        ),
        perception.PerceptionDecision(
            person_id=4,
            nickname="D",
            status="emit",
            action="T3_INQUIRY",
            tier="T3",
            allow_push=True,
            headline="T3-D",
        ),
    ]
    ordered = sort_perception_items(items)
    assert [x.tier for x in ordered] == ["T1", "T2", "T2", "T3"]

    plan = build_push_batches(items)
    assert len(plan["today_all"]) == 4
    assert len(plan["t1_direct"]) == 1
    assert len(plan["t2_t3_direct"]) == 0
    assert plan["digest"] is not None
    assert plan["digest"]["item_count"] == 3
    assert plan["external_message_count"] == 2  # 1 T1 + 1 Digest


def test_silent_watch_auto_recheck_on_trend_up() -> None:
    """R6/R7：静默观察中若温度回升 trend>=+5 或到达 recheck_on，自动重评。"""
    decision = evaluate_person_perception(
        person_id=16,
        nickname="周总",
        today=TODAY,
        last_active_date=TODAY - timedelta(days=1),
        temp_score=70,
        temp_trend=6,
        prev_state=PerceptionStateInput(
            state="silent_watch",
            reason_code="user_confirmed_busy",
            recheck_on=TODAY + timedelta(days=10),
        ),
        facts=[
            FactInput(
                id=1601,
                category="preference",
                content="想买一款低糖礼盒送长辈",
                status="confirmed",
                created_at=_dt(TODAY - timedelta(days=1)),
            )
        ],
    )
    assert "R7_SILENT_RECHECK" in decision.rules_hit
    assert decision.action == "T2_ADVICE"
