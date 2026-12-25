"""重复规则引擎单测（v1.1.2）。

纯函数测试，脱离 HTTP 与数据库，覆盖：
  · validate_rrule：合法规范化 + 各类非法规则 400
  · matches_date / next_occurrence：公历日/工作日/周/月末 31 日钳位/年（含闰日）
  · lunar=True：农历年重复（常规日期、闰月回退、小月 30→29 钳位）
  · COUNT / UNTIL / recur_end_on 终止边界
  · describe_rrule_zh 中文摘要
"""

from datetime import date

import pytest
from lunar_python import Lunar, LunarYear

from app.core.errors import AppError, ErrorCode
from app.services.recurrence import (
    describe_rrule_zh,
    expand_occurrences,
    matches_date,
    next_occurrence,
    validate_rrule,
)

# ── validate_rrule ─────────────────────────────────────────


def test_validate_rrule_normalizes_valid_rules() -> None:
    assert validate_rrule("freq=daily") == "FREQ=DAILY"
    assert validate_rrule("RRULE:FREQ=DAILY;INTERVAL=1") == "FREQ=DAILY"
    assert validate_rrule("FREQ=DAILY;INTERVAL=3") == "FREQ=DAILY;INTERVAL=3"
    assert (
        validate_rrule("freq=weekly;byday=fr,mo,we,mo")
        == "FREQ=WEEKLY;BYDAY=MO,WE,FR"
    )
    assert validate_rrule("FREQ=MONTHLY;BYMONTHDAY=31") == "FREQ=MONTHLY;BYMONTHDAY=31"
    assert validate_rrule("FREQ=YEARLY;COUNT=5") == "FREQ=YEARLY;COUNT=5"
    assert validate_rrule("FREQ=DAILY;UNTIL=20261231T235959Z") == "FREQ=DAILY;UNTIL=20261231"


@pytest.mark.parametrize(
    "bad_rule",
    [
        "",
        "   ",
        "RRULE:",
        "FREQ=HOURLY",
        "INTERVAL=2",
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=DAILY;INTERVAL=-1",
        "FREQ=DAILY;INTERVAL=abc",
        "FREQ=DAILY;BYDAY=MO",
        "FREQ=WEEKLY;BYDAY=XX",
        "FREQ=WEEKLY;BYMONTHDAY=15",
        "FREQ=MONTHLY;BYMONTHDAY=0",
        "FREQ=MONTHLY;BYMONTHDAY=32",
        "FREQ=DAILY;COUNT=0",
        "FREQ=DAILY;COUNT=5;UNTIL=20261231",
        "FREQ=DAILY;UNTIL=20260230",
        "FREQ=DAILY;FOO=BAR",
        "FREQ=DAILY;FREQ=WEEKLY",
        "NOT_A_RULE",
    ],
)
def test_validate_rrule_rejects_invalid(bad_rule: str) -> None:
    with pytest.raises(AppError) as exc:
        validate_rrule(bad_rule)
    assert exc.value.code is ErrorCode.VALIDATION_ERROR
    assert exc.value.status_code == 400


# ── Solar daily / weekdays / weekly ────────────────────────


def test_daily_matches_and_next() -> None:
    anchor = date(2026, 6, 1)
    assert matches_date("FREQ=DAILY", date(2026, 6, 1), anchor) is True
    assert matches_date("FREQ=DAILY", date(2026, 6, 5), anchor) is True
    assert matches_date("FREQ=DAILY", date(2026, 5, 31), anchor) is False

    assert matches_date("FREQ=DAILY;INTERVAL=3", date(2026, 6, 1), anchor) is True
    assert matches_date("FREQ=DAILY;INTERVAL=3", date(2026, 6, 2), anchor) is False
    assert matches_date("FREQ=DAILY;INTERVAL=3", date(2026, 6, 4), anchor) is True

    assert next_occurrence("FREQ=DAILY", date(2026, 6, 1)) == date(2026, 6, 2)
    assert next_occurrence("FREQ=DAILY;INTERVAL=3", date(2026, 6, 1)) == date(2026, 6, 4)


def test_weekdays_skips_weekend() -> None:
    rule = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    # 2026-06-01 is Monday, 2026-06-05 is Friday, 2026-06-06 Sat, 2026-06-07 Sun, 2026-06-08 Mon
    anchor = date(2026, 6, 1)
    assert matches_date(rule, date(2026, 6, 5), anchor) is True
    assert matches_date(rule, date(2026, 6, 6), anchor) is False
    assert matches_date(rule, date(2026, 6, 7), anchor) is False
    assert matches_date(rule, date(2026, 6, 8), anchor) is True

    assert next_occurrence(rule, date(2026, 6, 4)) == date(2026, 6, 5)
    assert next_occurrence(rule, date(2026, 6, 5)) == date(2026, 6, 8)


def test_weekly_biweekly_byday() -> None:
    rule = "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE,FR"
    anchor = date(2026, 6, 1)  # Monday
    assert matches_date(rule, date(2026, 6, 3), anchor) is True
    assert matches_date(rule, date(2026, 6, 8), anchor) is False  # off week
    assert matches_date(rule, date(2026, 6, 15), anchor) is True  # +2 weeks

    assert next_occurrence(rule, date(2026, 6, 1)) == date(2026, 6, 3)
    assert next_occurrence(rule, date(2026, 6, 5)) == date(2026, 6, 15)


# ── Monthly end-of-month clamping (31 -> 28/29/30) ─────────


def test_monthly_31st_clamps_end_of_month() -> None:
    rule = "FREQ=MONTHLY;BYMONTHDAY=31"
    anchor = date(2026, 1, 31)

    # 2026 non-leap year: Feb=28, Mar=31, Apr=30, May=31
    assert matches_date(rule, date(2026, 1, 31), anchor) is True
    assert matches_date(rule, date(2026, 2, 28), anchor) is True
    assert matches_date(rule, date(2026, 2, 27), anchor) is False
    assert matches_date(rule, date(2026, 3, 31), anchor) is True
    assert matches_date(rule, date(2026, 4, 30), anchor) is True

    assert next_occurrence(rule, date(2026, 1, 31)) == date(2026, 2, 28)
    assert next_occurrence(rule, date(2026, 2, 28)) == date(2026, 3, 31)
    assert next_occurrence(rule, date(2026, 3, 31)) == date(2026, 4, 30)
    assert next_occurrence(rule, date(2026, 4, 30)) == date(2026, 5, 31)

    # 2028 leap year: Feb=29
    assert next_occurrence(rule, date(2028, 1, 31)) == date(2028, 2, 29)
    assert next_occurrence(rule, date(2028, 2, 29)) == date(2028, 3, 31)


# ── Yearly solar & lunar ───────────────────────────────────


def test_yearly_solar_including_leap_day() -> None:
    assert next_occurrence("FREQ=YEARLY", date(2026, 5, 20)) == date(2027, 5, 20)
    assert next_occurrence("FREQ=YEARLY", date(2024, 2, 29)) == date(2025, 2, 28)
    assert matches_date("FREQ=YEARLY", date(2025, 2, 28), date(2024, 2, 29)) is True
    assert matches_date("FREQ=YEARLY", date(2028, 2, 29), date(2024, 2, 29)) is True


def test_yearly_lunar_regular_leap_and_small_month() -> None:
    # 1) 常规农历日期：2026 农历八月十五 -> 2027 农历八月十五
    s2026 = Lunar.fromYmd(2026, 8, 15).getSolar()
    d2026 = date(s2026.getYear(), s2026.getMonth(), s2026.getDay())
    s2027 = Lunar.fromYmd(2027, 8, 15).getSolar()
    d2027 = date(s2027.getYear(), s2027.getMonth(), s2027.getDay())

    assert next_occurrence("FREQ=YEARLY", d2026, lunar=True) == d2027
    assert matches_date("FREQ=YEARLY", d2027, d2026, lunar=True) is True
    assert matches_date("FREQ=YEARLY", d2026.replace(year=2027), d2026, lunar=True) is False

    # 2) 农历闰月安全回退：2025 有闰六月（-6），2026 无闰六月，应安全落到 2026 常规六月初一
    leap_s = Lunar.fromYmd(2025, -6, 1).getSolar()
    leap_d = date(leap_s.getYear(), leap_s.getMonth(), leap_s.getDay())
    next_d = next_occurrence("FREQ=YEARLY", leap_d, lunar=True)
    expected_2026 = Lunar.fromYmd(2026, 6, 1).getSolar()
    assert next_d == date(expected_2026.getYear(), expected_2026.getMonth(), expected_2026.getDay())

    # 3) 农历小月三十日安全钳位到廿九
    # 找到 2025–2030 中相邻两年同月分别有 30 天和 29 天的农历月
    for month in range(1, 13):
        m_cur = LunarYear.fromYear(2025).getMonth(month)
        m_nxt = LunarYear.fromYear(2026).getMonth(month)
        if m_cur and m_nxt and m_cur.getDayCount() == 30 and m_nxt.getDayCount() == 29:
            s_cur = Lunar.fromYmd(2025, month, 30).getSolar()
            s_nxt = Lunar.fromYmd(2026, month, 29).getSolar()
            d_cur = date(s_cur.getYear(), s_cur.getMonth(), s_cur.getDay())
            d_nxt = date(s_nxt.getYear(), s_nxt.getMonth(), s_nxt.getDay())
            assert next_occurrence("FREQ=YEARLY", d_cur, lunar=True) == d_nxt
            break
    else:
        pytest.fail("未找到 30→29 天过渡农历月样本")


# ── COUNT / UNTIL / recur_end_on ───────────────────────────


def test_count_until_and_recur_end_on_boundaries() -> None:
    # COUNT=3
    assert next_occurrence("FREQ=DAILY;COUNT=3", date(2026, 6, 1), occurrence_count=1) == date(
        2026, 6, 2
    )
    assert next_occurrence("FREQ=DAILY;COUNT=3", date(2026, 6, 2), occurrence_count=2) == date(
        2026, 6, 3
    )
    assert next_occurrence("FREQ=DAILY;COUNT=3", date(2026, 6, 3), occurrence_count=3) is None

    assert matches_date("FREQ=DAILY;COUNT=3", date(2026, 6, 3), date(2026, 6, 1)) is True
    assert matches_date("FREQ=DAILY;COUNT=3", date(2026, 6, 4), date(2026, 6, 1)) is False

    # UNTIL
    assert next_occurrence("FREQ=DAILY;UNTIL=20260602", date(2026, 6, 1)) == date(2026, 6, 2)
    assert next_occurrence("FREQ=DAILY;UNTIL=20260602", date(2026, 6, 2)) is None
    assert matches_date("FREQ=DAILY;UNTIL=20260602", date(2026, 6, 3), date(2026, 6, 1)) is False

    # recur_end_on
    assert (
        next_occurrence("FREQ=DAILY", date(2026, 6, 1), recur_end_on=date(2026, 6, 2))
        == date(2026, 6, 2)
    )
    assert next_occurrence("FREQ=DAILY", date(2026, 6, 2), recur_end_on=date(2026, 6, 2)) is None
    assert (
        matches_date(
            "FREQ=DAILY", date(2026, 6, 3), date(2026, 6, 1), recur_end_on=date(2026, 6, 2)
        )
        is False
    )


# ── describe_rrule_zh ──────────────────────────────────────


def test_describe_rrule_zh() -> None:
    assert describe_rrule_zh(None) == "不重复"
    assert describe_rrule_zh("FREQ=DAILY") == "每天"
    assert describe_rrule_zh("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR") == "每个工作日"
    assert describe_rrule_zh("FREQ=WEEKLY;BYDAY=MO,WE,FR") == "每周一、三、五"
    assert describe_rrule_zh("FREQ=MONTHLY;BYMONTHDAY=31") == "每月 31 日"
    assert describe_rrule_zh("FREQ=YEARLY", lunar=True) == "每年（农历）"
    assert (
        describe_rrule_zh("FREQ=DAILY;COUNT=5", recur_end_on=date(2026, 12, 31))
        == "每天，共 5 次，截至 2026-12-31"
    )


# ── P0#2 & P1#4 regressions ────────────────────────────────


def test_expand_occurrences_clamping_until_z_and_bounds() -> None:
    # UNTIL=...Z 不抛 naive/aware TypeError，且严格遵守截止日期
    days_until = expand_occurrences(
        "FREQ=DAILY;UNTIL=20260605T235959Z",
        anchor_date=date(2026, 6, 1),
        start=date(2026, 6, 1),
        end=date(2026, 6, 30),
    )
    assert days_until == [
        date(2026, 6, 1),
        date(2026, 6, 2),
        date(2026, 6, 3),
        date(2026, 6, 4),
        date(2026, 6, 5),
    ]

    # MONTHLY BYMONTHDAY=31 钳位到 28/29/30，不跳过小月
    days_m31 = expand_occurrences(
        "FREQ=MONTHLY;BYMONTHDAY=31",
        anchor_date=date(2026, 1, 31),
        start=date(2026, 1, 1),
        end=date(2026, 5, 31),
    )
    assert days_m31 == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
        date(2026, 5, 31),
    ]

    # max_items 提前截断防 DoS
    capped = expand_occurrences(
        "FREQ=DAILY",
        anchor_date=date(2026, 1, 1),
        start=date(2026, 1, 1),
        end=date(2026, 12, 31),
        max_items=5,
    )
    assert len(capped) == 5
    assert capped[-1] == date(2026, 1, 5)


def test_next_occurrence_anchor_prevents_multistep_drift() -> None:
    # 1) 公历 2 月 29 日跨平年不漂移，2028 闰年恢复 02-29
    anchor_leap = date(2024, 2, 29)
    cur = anchor_leap
    seq = []
    for _ in range(4):
        nxt = next_occurrence("FREQ=YEARLY", cur, anchor_date=anchor_leap)
        assert nxt is not None
        seq.append(nxt)
        cur = nxt
    assert seq == [date(2025, 2, 28), date(2026, 2, 28), date(2027, 2, 28), date(2028, 2, 29)]

    # 2) 无 BYMONTHDAY 的 FREQ=MONTHLY 从 01-31 -> 02-28 -> 03-31 不漂移
    anchor_m = date(2026, 1, 31)
    m2 = next_occurrence("FREQ=MONTHLY", anchor_m, anchor_date=anchor_m)
    assert m2 == date(2026, 2, 28)
    m3 = next_occurrence("FREQ=MONTHLY", m2, anchor_date=anchor_m)
    assert m3 == date(2026, 3, 31)

    # 3) 农历 2023 腊月三十（2024-02-09）：
    # 2024-2028 连续小月钳位至廿九，2029 大月恢复腊月三十（2030-02-02）
    anchor_l30 = date(2024, 2, 9)
    cur_l = anchor_l30
    for _ in range(6):
        nxt_l = next_occurrence("FREQ=YEARLY", cur_l, lunar=True, anchor_date=anchor_l30)
        assert nxt_l is not None
        cur_l = nxt_l
    assert cur_l == date(2030, 2, 2)

    # 4) 农历闰月（2025 闰六月初一）：2026 回退常规六月，但 anchor_date 保留 is_leap，
    # 下一个含闰六月的农历年（2036）仍落闰六月初一
    s_leap25 = Lunar.fromYmd(2025, -6, 1).getSolar()
    anchor_leap_lunar = date(s_leap25.getYear(), s_leap25.getMonth(), s_leap25.getDay())
    d26 = next_occurrence(
        "FREQ=YEARLY", anchor_leap_lunar, lunar=True, anchor_date=anchor_leap_lunar
    )
    assert d26 is not None
    # 找到 2025 之后下一个含闰六月的年份
    next_leap6_year = next(
        y for y in range(2026, 2060) if LunarYear.fromYear(y).getLeapMonth() == 6
    )
    s_prev = Lunar.fromYmd(next_leap6_year - 1, 6, 1).getSolar()
    d_prev = date(s_prev.getYear(), s_prev.getMonth(), s_prev.getDay())
    d_leap_again = next_occurrence(
        "FREQ=YEARLY", d_prev, lunar=True, anchor_date=anchor_leap_lunar
    )
    s_expected = Lunar.fromYmd(next_leap6_year, -6, 1).getSolar()
    assert d_leap_again == date(s_expected.getYear(), s_expected.getMonth(), s_expected.getDay())
