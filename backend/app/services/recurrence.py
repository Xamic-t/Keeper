"""重复规则引擎（v1.1.2）：RFC 5545 RRULE 子集 + 农历年重复。

对应文档：specs/10-todos.md、`docs/技术架构/数据库设计.md` §5.12

设计原则：
  · 零 fastapi 依赖，纯函数可脱离 HTTP/DB 单测
  · 复用 `python-dateutil` (`dateutil.rrule`) 与 `lunar-python` (`Lunar`/`LunarYear`/`Solar`)
  · 月末安全钳位（如 BYMONTHDAY=31 在 2/4/6/9/11 月自动落当月最后一天）
  · 农历年重复安全处理闰月缺失与小月无三十（闰月缺失回退常规月，30 日钳位至 29 日）
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from dateutil.rrule import FR, MO, SA, SU, TH, TU, WE, WEEKLY, weekday
from dateutil.rrule import rrule as du_rrule
from lunar_python import Lunar, LunarYear, Solar

from app.core.errors import AppError, ErrorCode

VALID_FREQS = frozenset({"DAILY", "WEEKLY", "MONTHLY", "YEARLY"})
VALID_KEYS = frozenset({"FREQ", "INTERVAL", "BYDAY", "BYMONTHDAY", "COUNT", "UNTIL"})
WEEKDAY_ORDER: tuple[str, ...] = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
WEEKDAY_INDEX: dict[str, int] = {code: idx for idx, code in enumerate(WEEKDAY_ORDER)}
WEEKDAY_DU: dict[str, weekday] = {
    "MO": MO,
    "TU": TU,
    "WE": WE,
    "TH": TH,
    "FR": FR,
    "SA": SA,
    "SU": SU,
}
WEEKDAY_DU_BY_IDX: tuple[weekday, ...] = (MO, TU, WE, TH, FR, SA, SU)
WEEKDAY_ZH: dict[str, str] = {
    "MO": "一",
    "TU": "二",
    "WE": "三",
    "TH": "四",
    "FR": "五",
    "SA": "六",
    "SU": "日",
}

MAX_INTERVAL = 999
MAX_COUNT = 9999
_UNTIL_RE = re.compile(r"^(\d{8})(?:T(\d{6})Z?)?$")


@dataclass(frozen=True, slots=True)
class ParsedRrule:
    """校验后的结构化 RRULE。"""

    freq: str
    interval: int = 1
    byday: tuple[str, ...] = ()
    bymonthday: tuple[int, ...] = ()
    count: int | None = None
    until: date | None = None

    def canonical(self) -> str:
        parts = [f"FREQ={self.freq}"]
        if self.interval > 1:
            parts.append(f"INTERVAL={self.interval}")
        if self.byday:
            parts.append(f"BYDAY={','.join(self.byday)}")
        if self.bymonthday:
            parts.append(f"BYMONTHDAY={','.join(str(d) for d in self.bymonthday)}")
        if self.count is not None:
            parts.append(f"COUNT={self.count}")
        if self.until is not None:
            parts.append(f"UNTIL={self.until.strftime('%Y%m%d')}")
        return ";".join(parts)


def _bad_rrule(reason: str) -> AppError:
    return AppError(ErrorCode.VALIDATION_ERROR, f"重复规则不合法：{reason}", status_code=400)


def _parse_int(raw: str, *, name: str, lo: int, hi: int) -> int:
    if not raw.isdigit():
        raise _bad_rrule(f"{name} 必须是整数")
    val = int(raw)
    if val < lo or val > hi:
        raise _bad_rrule(f"{name} 必须在 {lo}–{hi} 之间")
    return val


def _parse_until(raw: str) -> date:
    match = _UNTIL_RE.match(raw)
    if match is None:
        raise _bad_rrule("UNTIL 格式应为 YYYYMMDD 或 YYYYMMDDTHHMMSSZ")
    ymd = match.group(1)
    hms = match.group(2)
    try:
        parsed_date = date(int(ymd[0:4]), int(ymd[4:6]), int(ymd[6:8]))
        if hms is not None:
            time(int(hms[0:2]), int(hms[2:4]), int(hms[4:6]))
    except ValueError as exc:
        raise _bad_rrule("UNTIL 日期无效") from exc
    return parsed_date


def parse_rrule(raw: str) -> ParsedRrule:
    """解析并校验 RFC 5545 RRULE 子集。非法输入抛 AppError(VALIDATION_ERROR, 400)。"""
    if not isinstance(raw, str) or not raw.strip():
        raise _bad_rrule("规则不能为空")

    text = raw.strip().upper()
    if text.startswith("RRULE:"):
        text = text[6:].strip()
    if not text:
        raise _bad_rrule("规则不能为空")

    kv: dict[str, str] = {}
    for token in text.split(";"):
        if not token:
            continue
        if "=" not in token:
            raise _bad_rrule("缺少等号")
        key, val = token.split("=", 1)
        key = key.strip()
        val = val.strip()
        if key not in VALID_KEYS:
            raise _bad_rrule(f"不支持的参数 {key}")
        if key in kv:
            raise _bad_rrule(f"重复参数 {key}")
        if not val:
            raise _bad_rrule(f"参数 {key} 不能为空")
        kv[key] = val

    freq = kv.get("FREQ")
    if freq not in VALID_FREQS:
        raise _bad_rrule("FREQ 仅支持 DAILY/WEEKLY/MONTHLY/YEARLY")

    interval = (
        _parse_int(kv["INTERVAL"], name="INTERVAL", lo=1, hi=MAX_INTERVAL)
        if "INTERVAL" in kv
        else 1
    )

    byday: tuple[str, ...] = ()
    if "BYDAY" in kv:
        if freq != "WEEKLY":
            raise _bad_rrule("BYDAY 仅支持与 FREQ=WEEKLY 组合")
        raw_days = [item.strip() for item in kv["BYDAY"].split(",") if item.strip()]
        if not raw_days:
            raise _bad_rrule("BYDAY 不能为空")
        invalid = [d for d in raw_days if d not in WEEKDAY_INDEX]
        if invalid:
            raise _bad_rrule(f"非法星期缩写：{','.join(invalid)}")
        byday = tuple(sorted(set(raw_days), key=lambda d: WEEKDAY_INDEX[d]))

    bymonthday: tuple[int, ...] = ()
    if "BYMONTHDAY" in kv:
        if freq != "MONTHLY":
            raise _bad_rrule("BYMONTHDAY 仅支持与 FREQ=MONTHLY 组合")
        raw_mdays = [item.strip() for item in kv["BYMONTHDAY"].split(",") if item.strip()]
        if not raw_mdays:
            raise _bad_rrule("BYMONTHDAY 不能为空")
        parsed_days = [_parse_int(item, name="BYMONTHDAY", lo=1, hi=31) for item in raw_mdays]
        bymonthday = tuple(sorted(set(parsed_days)))

    count = _parse_int(kv["COUNT"], name="COUNT", lo=1, hi=MAX_COUNT) if "COUNT" in kv else None
    until = _parse_until(kv["UNTIL"]) if "UNTIL" in kv else None
    if count is not None and until is not None:
        raise _bad_rrule("COUNT 与 UNTIL 不能同时指定")

    return ParsedRrule(
        freq=freq,
        interval=interval,
        byday=byday,
        bymonthday=bymonthday,
        count=count,
        until=until,
    )


def validate_rrule(rrule: str) -> str:
    """校验并返回规范化 RRULE 字符串；非法抛 AppError(VALIDATION_ERROR, 400)。"""
    return parse_rrule(rrule).canonical()


def _effective_end(parsed: ParsedRrule, recur_end_on: date | None) -> date | None:
    if parsed.until is None:
        return recur_end_on
    if recur_end_on is None:
        return parsed.until
    return min(parsed.until, recur_end_on)


def _clamp_solar_date(year: int, month: int, day: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day, last_day))


def _solar_to_lunar_parts(day: date) -> tuple[int, int, int, bool]:
    """公历转农历：(lunar_year, lunar_month[1..12], lunar_day[1..30], is_leap)。"""
    lunar_obj = Solar.fromYmd(day.year, day.month, day.day).getLunar()
    raw_month = lunar_obj.getMonth()
    return lunar_obj.getYear(), abs(raw_month), lunar_obj.getDay(), raw_month < 0


def _lunar_to_solar_safe(
    lunar_year: int, lunar_month: int, lunar_day: int, is_leap: bool
) -> date | None:
    """农历安全转公历：闰月缺失回退常规月，小月无 30 日自动钳位到 29 日。"""
    try:
        ly_obj = LunarYear.fromYear(lunar_year)
        leap_month = ly_obj.getLeapMonth()
        resolved_month = -lunar_month if (is_leap and leap_month == lunar_month) else lunar_month
        month_obj = ly_obj.getMonth(resolved_month)
        if month_obj is None:
            return None
        clamped_day = min(lunar_day, month_obj.getDayCount())
        solar = Lunar.fromYmd(lunar_year, resolved_month, clamped_day).getSolar()
        return date(solar.getYear(), solar.getMonth(), solar.getDay())
    except Exception:  # noqa: BLE001 — 农历库对越界年份可能抛多种异常
        return None


def _weekly_rule(
    parsed: ParsedRrule,
    anchor_date: date,
    *,
    count: int | None = None,
    until: date | None = None,
) -> du_rrule:
    byweekdays = (
        tuple(WEEKDAY_DU[code] for code in parsed.byday)
        if parsed.byday
        else (WEEKDAY_DU_BY_IDX[anchor_date.weekday()],)
    )
    until_dt = datetime.combine(until, time.max) if until is not None else None
    return du_rrule(
        WEEKLY,
        dtstart=datetime.combine(anchor_date, time.min),
        interval=parsed.interval,
        byweekday=byweekdays,
        wkst=MO,
        count=count,
        until=until_dt,
    )


def _matches_monthly(parsed: ParsedRrule, target_date: date, anchor_date: date) -> bool:
    month_diff = (target_date.year - anchor_date.year) * 12 + (
        target_date.month - anchor_date.month
    )
    if month_diff < 0 or month_diff % parsed.interval != 0:
        return False

    raw_days = parsed.bymonthday or (anchor_date.day,)
    last_target = calendar.monthrange(target_date.year, target_date.month)[1]
    clamped_target = {min(d, last_target) for d in raw_days}
    if target_date.day not in clamped_target:
        return False

    if parsed.count is None:
        return True

    # 计算从 anchor_date 到 target_date（含）共有几次命中
    occurrences = 0
    for step in range(0, month_diff + 1, parsed.interval):
        total_m = anchor_date.year * 12 + (anchor_date.month - 1) + step
        yy, mm0 = divmod(total_m, 12)
        mm = mm0 + 1
        last_d = calendar.monthrange(yy, mm)[1]
        for day_num in sorted({min(d, last_d) for d in raw_days}):
            cand = date(yy, mm, day_num)
            if cand < anchor_date or cand > target_date:
                continue
            occurrences += 1
            if occurrences > parsed.count:
                return False
    return occurrences <= parsed.count


def matches_date(
    rrule: str,
    target_date: date,
    anchor_date: date,
    lunar: bool = False,
    recur_end_on: date | None = None,
) -> bool:
    """判断 target_date 是否命中自 anchor_date 起算的重复规则。"""
    parsed = parse_rrule(rrule)
    if target_date < anchor_date:
        return False

    end_limit = _effective_end(parsed, recur_end_on)
    if end_limit is not None and target_date > end_limit:
        return False

    if parsed.freq == "DAILY":
        delta = (target_date - anchor_date).days
        if delta % parsed.interval != 0:
            return False
        if parsed.count is not None and (delta // parsed.interval) + 1 > parsed.count:
            return False
        return True

    if parsed.freq == "WEEKLY":
        target_weekdays = (
            {WEEKDAY_INDEX[code] for code in parsed.byday}
            if parsed.byday
            else {anchor_date.weekday()}
        )
        if target_date.weekday() not in target_weekdays:
            return False
        if parsed.count is None:
            anchor_monday = anchor_date - timedelta(days=anchor_date.weekday())
            target_monday = target_date - timedelta(days=target_date.weekday())
            week_diff = (target_monday - anchor_monday).days // 7
            return week_diff >= 0 and week_diff % parsed.interval == 0
        rule = _weekly_rule(parsed, anchor_date, count=parsed.count)
        dt_start = datetime.combine(target_date, time.min)
        dt_end = datetime.combine(target_date, time.max)
        return bool(rule.between(dt_start, dt_end, inc=True))

    if parsed.freq == "MONTHLY":
        return _matches_monthly(parsed, target_date, anchor_date)

    # FREQ=YEARLY
    if lunar:
        a_ly, a_lm, a_ld, a_leap = _solar_to_lunar_parts(anchor_date)
        t_ly, _t_lm, _t_ld, _t_leap = _solar_to_lunar_parts(target_date)
        ly_diff = t_ly - a_ly
        if ly_diff < 0 or ly_diff % parsed.interval != 0:
            return False
        if parsed.count is not None and (ly_diff // parsed.interval) + 1 > parsed.count:
            return False
        expected = _lunar_to_solar_safe(t_ly, a_lm, a_ld, a_leap)
        return expected == target_date

    year_diff = target_date.year - anchor_date.year
    if year_diff < 0 or year_diff % parsed.interval != 0:
        return False
    if parsed.count is not None and (year_diff // parsed.interval) + 1 > parsed.count:
        return False
    return target_date == _clamp_solar_date(target_date.year, anchor_date.month, anchor_date.day)


def next_occurrence(
    rrule: str,
    current_date: date,
    lunar: bool = False,
    recur_end_on: date | None = None,
    occurrence_count: int = 1,
    anchor_date: date | None = None,
) -> date | None:
    """计算严格晚于 current_date 的下一次发生日期；超限（COUNT/UNTIL/recur_end_on）返回 None。

    anchor_date 用于多步推进防漂移（如公历 2/29、月末无 BYMONTHDAY 31 日、农历大月 30 日与闰月）。
    """
    parsed = parse_rrule(rrule)
    if parsed.count is not None and occurrence_count >= parsed.count:
        return None

    anchor = anchor_date or current_date
    candidate: date | None = None
    if parsed.freq == "DAILY":
        candidate = current_date + timedelta(days=parsed.interval)

    elif parsed.freq == "WEEKLY":
        dtstart_day = anchor if anchor <= current_date else current_date
        rule = _weekly_rule(parsed, dtstart_day)
        nxt = rule.after(datetime.combine(current_date, time.min), inc=False)
        candidate = nxt.date() if nxt is not None else None

    elif parsed.freq == "MONTHLY":
        raw_days = parsed.bymonthday or (anchor.day,)
        last_cur = calendar.monthrange(current_date.year, current_date.month)[1]
        later_in_month = sorted(
            {min(d, last_cur) for d in raw_days if min(d, last_cur) > current_date.day}
        )
        if later_in_month:
            candidate = date(current_date.year, current_date.month, later_in_month[0])
        else:
            total_m = current_date.year * 12 + (current_date.month - 1) + parsed.interval
            ny, nm0 = divmod(total_m, 12)
            nm = nm0 + 1
            last_next = calendar.monthrange(ny, nm)[1]
            next_days = sorted({min(d, last_next) for d in raw_days})
            candidate = date(ny, nm, next_days[0])

    else:  # YEARLY
        if lunar:
            _, a_lm, a_ld, a_leap = _solar_to_lunar_parts(anchor)
            cur_ly, _, _, _ = _solar_to_lunar_parts(current_date)
            next_ly = cur_ly + parsed.interval
            candidate = _lunar_to_solar_safe(next_ly, a_lm, a_ld, a_leap)
            if candidate is not None and candidate <= current_date:
                candidate = _lunar_to_solar_safe(next_ly + parsed.interval, a_lm, a_ld, a_leap)
        else:
            candidate = _clamp_solar_date(
                current_date.year + parsed.interval, anchor.month, anchor.day
            )

    if candidate is None:
        return None

    end_limit = _effective_end(parsed, recur_end_on)
    if end_limit is not None and candidate > end_limit:
        return None

    return candidate


def expand_occurrences(
    rrule: str,
    anchor_date: date,
    start: date,
    end: date,
    *,
    lunar: bool = False,
    recur_end_on: date | None = None,
    max_items: int = 500,
) -> list[date]:
    """在 [start, end] 内有界展开重复规则（支持月末钳位、UNTIL=...Z 与 max_items 提前终止）。"""
    if max_items <= 0 or end < start or end < anchor_date:
        return []

    parsed = parse_rrule(rrule)
    end_limit = _effective_end(parsed, recur_end_on)
    bound = min(end, end_limit) if end_limit is not None else end
    if bound < start or bound < anchor_date:
        return []

    out: list[date] = []
    if parsed.freq == "DAILY":
        step = (
            0
            if start <= anchor_date
            else ((start - anchor_date).days + parsed.interval - 1) // parsed.interval
        )
        while len(out) < max_items:
            if parsed.count is not None and step + 1 > parsed.count:
                break
            cand = anchor_date + timedelta(days=step * parsed.interval)
            if cand > bound:
                break
            if cand >= start:
                out.append(cand)
            step += 1
        return out

    if parsed.freq == "WEEKLY":
        target_wds = (
            tuple(WEEKDAY_INDEX[code] for code in parsed.byday)
            if parsed.byday
            else (anchor_date.weekday(),)
        )
        anchor_monday = anchor_date - timedelta(days=anchor_date.weekday())
        if parsed.count is None:
            eff_start = max(start, anchor_date)
            start_monday = eff_start - timedelta(days=eff_start.weekday())
            week_diff = (start_monday - anchor_monday).days // 7
            rem = week_diff % parsed.interval
            if rem != 0:
                week_diff += parsed.interval - rem
            while len(out) < max_items:
                week_mon = anchor_monday + timedelta(days=week_diff * 7)
                if week_mon > bound:
                    break
                for wd in target_wds:
                    cand = week_mon + timedelta(days=wd)
                    if cand < anchor_date or cand < start:
                        continue
                    if cand > bound:
                        return out
                    out.append(cand)
                    if len(out) >= max_items:
                        return out
                week_diff += parsed.interval
            return out

        seen = 0
        week_diff = 0
        while len(out) < max_items:
            week_mon = anchor_monday + timedelta(days=week_diff * 7)
            if week_mon > bound:
                break
            for wd in target_wds:
                cand = week_mon + timedelta(days=wd)
                if cand < anchor_date:
                    continue
                seen += 1
                if seen > parsed.count:
                    return out
                if cand > bound:
                    return out
                if cand >= start:
                    out.append(cand)
                    if len(out) >= max_items:
                        return out
            week_diff += parsed.interval
        return out

    if parsed.freq == "MONTHLY":
        raw_days = parsed.bymonthday or (anchor_date.day,)
        seen = 0
        if parsed.count is None:
            m_diff = max(
                0, (start.year - anchor_date.year) * 12 + (start.month - anchor_date.month)
            )
            rem = m_diff % parsed.interval
            if rem != 0:
                m_diff += parsed.interval - rem
            step = m_diff
        else:
            step = 0
        base_m = anchor_date.year * 12 + (anchor_date.month - 1)
        while len(out) < max_items:
            yy, mm0 = divmod(base_m + step, 12)
            mm = mm0 + 1
            if date(yy, mm, 1) > bound:
                break
            last_d = calendar.monthrange(yy, mm)[1]
            for d_num in sorted({min(d, last_d) for d in raw_days}):
                cand = date(yy, mm, d_num)
                if cand < anchor_date:
                    continue
                if parsed.count is not None:
                    seen += 1
                    if seen > parsed.count:
                        return out
                if cand > bound:
                    return out
                if cand >= start:
                    out.append(cand)
                    if len(out) >= max_items:
                        return out
            step += parsed.interval
        return out

    # YEARLY
    seen = 0
    if lunar:
        a_ly, a_lm, a_ld, a_leap = _solar_to_lunar_parts(anchor_date)
        if parsed.count is None:
            y_diff = max(0, start.year - 1 - a_ly)
            step = (y_diff // parsed.interval) * parsed.interval
        else:
            step = 0
        while len(out) < max_items:
            cand = _lunar_to_solar_safe(a_ly + step, a_lm, a_ld, a_leap)
            if cand is None:
                break
            if cand < anchor_date:
                step += parsed.interval
                continue
            if parsed.count is not None:
                seen += 1
                if seen > parsed.count:
                    break
            if cand > bound:
                break
            if cand >= start:
                out.append(cand)
            step += parsed.interval
        return out

    if parsed.count is None:
        y_diff = max(0, start.year - anchor_date.year)
        rem = y_diff % parsed.interval
        if rem != 0:
            y_diff += parsed.interval - rem
        step = y_diff
    else:
        step = 0
    while len(out) < max_items:
        yy = anchor_date.year + step
        if yy > bound.year:
            break
        cand = _clamp_solar_date(yy, anchor_date.month, anchor_date.day)
        if cand < anchor_date:
            step += parsed.interval
            continue
        if parsed.count is not None:
            seen += 1
            if seen > parsed.count:
                break
        if cand > bound:
            break
        if cand >= start:
            out.append(cand)
        step += parsed.interval
    return out


def describe_rrule_zh(
    rrule: str | None,
    lunar: bool = False,
    recur_end_on: date | None = None,
) -> str:
    """把 RRULE 转成简洁的中文描述。"""
    if not rrule:
        return "不重复"

    parsed = parse_rrule(rrule)
    iv = parsed.interval

    if parsed.freq == "DAILY":
        base = "每天" if iv == 1 else f"每 {iv} 天"
    elif parsed.freq == "WEEKLY":
        days = parsed.byday
        if iv == 1 and days == ("MO", "TU", "WE", "TH", "FR"):
            base = "每个工作日"
        elif iv == 1 and days == ("SA", "SU"):
            base = "每周末"
        elif iv == 1 and len(days) == 7:
            base = "每天"
        elif days:
            prefix = "每周" if iv == 1 else f"每 {iv} 周"
            base = f"{prefix}{'、'.join(WEEKDAY_ZH[d] for d in days)}"
        else:
            base = "每周" if iv == 1 else f"每 {iv} 周"
    elif parsed.freq == "MONTHLY":
        prefix = "每月" if iv == 1 else f"每 {iv} 个月"
        if parsed.bymonthday:
            days_text = "、".join(f"{d} 日" for d in parsed.bymonthday)
            base = f"{prefix} {days_text}"
        else:
            base = prefix
    else:  # YEARLY
        prefix = "每年" if iv == 1 else f"每 {iv} 年"
        base = f"{prefix}（农历）" if lunar else prefix

    suffixes: list[str] = []
    if parsed.count is not None:
        suffixes.append(f"共 {parsed.count} 次")
    end_limit = _effective_end(parsed, recur_end_on)
    if end_limit is not None:
        suffixes.append(f"截至 {end_limit.isoformat()}")

    return "，".join([base, *suffixes]) if suffixes else base
