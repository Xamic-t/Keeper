"""需求感知引擎（v1.1.0 · 完整落地《需求感知方案》R1–R8 + §4 + §12）。

设计原则：
  ① 核心规则与状态机为纯函数（零数据库依赖），可离线全量验证 `CE-01 ~ CE-12`；
  ② 严格遵守零信任口径：只消费 `status == 'confirmed'` 事实，过滤 `pending`/`rejected`/`revoked`；
  ③ 日历事件（birthday/festival/payment_due/custom）走平行独立通道，不受静默观察与冷却拦截；
  ④ 服务层严禁 `import fastapi`，所有数据库查询依赖 PostgreSQL RLS，绝不手写 `where user_id`；
  ⑤ 隐私红线：日志仅记 `person_id` / `fact_id` / `rule_id` / `action` / `type(exc).__name__`。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.perception import PerceptionState
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.temperature import TemperatureSnapshot
from app.services import product_guard

logger = logging.getLogger(__name__)

# ── R1–R8 & §4 核心阈值常量（docs/产品设计/需求感知方案.md）────────────
HARD_SILENCE_DAYS = 60
S1_MAX_AGE_DAYS = 14
S2_FALLBACK_ACTIVE_DAYS = 30
S2_POST_CARE_DAYS = 7
S3_MAX_AGE_DAYS = 21
S4_MAX_AGE_DAYS = 14
T1_KEEP_DAYS = 3

# §12 已拍板默认冷却与连续忽略参数
FACT_COOLDOWN_DAYS = 7
IGNORE_1_COOLDOWN_DAYS = 7
IGNORE_2_COOLDOWN_DAYS = 14
INQUIRY_RECHECK_DAYS = 14
BUSY_FALLBACK_RECHECK_DAYS = 31

# R7 误报控制闸门（ARCHITECTURE §23.12）
ALERT_MIN_DROP = 20
ALERT_MIN_DECLINING_FACTORS = 3
TREND_UP_RECHECK = 5
TREND_DOWN_THRESHOLD = -5

# R4 高轮次互怼/争执保护
HIGH_TURNS_THRESHOLD = 6
HIGH_TURNS_DAYS = 7

# §12 #3 外部推送预算：T1 逐条 + T2/T3 超 2 条合并为 1 条晨报摘要
DIGEST_T2T3_THRESHOLD = 2

# 固定日历事件类型（R4/R5 永久硬隔离）
PROTECTED_CALENDAR_EVENT_TYPES = frozenset({"birthday", "festival", "payment_due", "custom"})

VALID_SCENE_ROLES = frozenset({"emotional_care", "busy_hold", "advice_seek", "social_opening"})
VALID_RESPOND_ANSWERS = frozenset({"busy", "not_busy", "yes", "no", "done", "to_todo", "ignore"})

# ── R2 确定性关键词词表 ────────────────────────────────────────────────
_S1_EMOTIONAL_KEYWORDS: tuple[str, ...] = (
    "生病",
    "住院",
    "发烧",
    "输液",
    "手术",
    "吐槽",
    "抱怨",
    "破损",
    "压坏",
    "失眠",
    "难受",
    "焦虑",
    "崩溃",
    "失业",
    "被坑",
    "分手",
    "吵架",
    "催退款",
    "退款",
    "售后",
    "突发病",
    "心情很差",
    "心情不好",
    "好累",
    "委屈",
    "烦死",
)

_S2_BUSY_KEYWORDS: tuple[str, ...] = (
    "高考",
    "中考",
    "考研",
    "考试",
    "装修",
    "搬家",
    "出差",
    "陪床",
    "加班",
    "月子",
    "结婚",
    "开业",
    "住院陪床",
)

_S3_ADVICE_KEYWORDS: tuple[str, ...] = (
    "想买",
    "想找",
    "打算买",
    "求推荐",
    "问一下",
    "送长辈",
    "送礼",
    "挑款",
    "推荐一款",
    "哪款",
    "之前那款",
)

_S4_OPENING_KEYWORDS: tuple[str, ...] = (
    "随时找我",
    "有空喝茶",
    "随时聊",
    "找我玩",
    "来坐坐",
    "最近闲",
    "有空来坐",
    "随时来找我",
)

_S4_POLITE_CLOSE_EXCLUSIONS: tuple[str, ...] = (
    "改天再聊",
    "先忙了",
    "先忙啦",
    "下次再说",
    "回头聊",
    "改天约",
    "改天喝茶",
    "改天联系",
)

_CONFLICT_KEYWORDS: tuple[str, ...] = (
    "吵架",
    "误会",
    "互怼",
    "生气",
    "凭什么",
    "不讲理",
    "投诉",
    "催退款",
    "退款",
    "破损",
    "气死",
)

# ── 越界黑名单词后置校验词表（§11 红线 6）─────────────────────────────
_FORBIDDEN_BLAME_WORDS: tuple[str, ...] = (
    "疏远",
    "冷淡",
    "拉黑",
    "讨厌你",
    "不理你",
    "嫌弃你",
    "变心",
)
_FORBIDDEN_HARD_SELL_WORDS: tuple[str, ...] = (
    "限时秒杀",
    "爆款折扣",
    "强烈推荐购买",
    "下单转化",
    "购买转化",
    "促单",
    "逼单",
    "成交时机",
    "购买意向分",
)
_FORBIDDEN_T1_COMMERCE_WORDS: tuple[str, ...] = (
    "优惠券",
    "优惠",
    "下单",
    "链接",
    "复购",
    "升级会员",
    "折扣",
    "推荐一款",
    "卖给你",
)
_FORBIDDEN_BANTER_PRAISE_WORDS: tuple[str, ...] = (
    "聊得很热络",
    "关系升温",
    "聊得很开心",
    "非常投机",
    "感情真好",
)
_AMOUNT_COMPARISON_RE = re.compile(
    r"(刷了|消费了|花了|给了|送了|转了)\s*\d+[\d.,]*\s*元?.{0,12}(只回|回了|回礼|送了|给回)\s*\d+"
)

TIER_RANK: dict[str, int] = {"T1": 1, "T2": 2, "T3": 3}

# ── 纯数据结构 ─────────────────────────────────────────────────────────


@dataclass(slots=True)
class FactInput:
    """纯规则引擎消费的事实输入（兼容 ORM `Fact` 与离线测试构造）。"""

    id: int | None
    category: str
    content: str
    status: str = "confirmed"
    layer: str | None = None
    scene_role: str | None = None
    ends_at: date | None = None
    captured_at: datetime | None = None
    last_confirmed_at: datetime | None = None
    created_at: datetime | None = None
    source_id: int | None = None
    min_said_at: datetime | None = None


@dataclass(slots=True)
class PerceptionSignal:
    """R2/R3 抽取并打上生命周期标签的一条有效信号。"""

    role: str  # emotional_care | busy_hold | advice_seek | social_opening
    lifecycle: str  # active | active_busy | post_event_care | expired
    fact_id: int | None
    content: str
    occurred_at: datetime
    age_days: int
    ends_at: date | None = None
    source_rule: str = "keyword"  # scene_role | keyword


@dataclass(slots=True)
class PerceptionStateInput:
    """当前持久化状态快照（纯函数输入）。"""

    state: str = "active"  # active | silent_watch | cooldown | expired
    source_fact_id: int | None = None
    reason_code: str | None = None
    recheck_on: date | None = None
    ignore_streak: int = 0
    cooldown_until: date | None = None
    last_notified_at: datetime | None = None
    last_responded_at: datetime | None = None


@dataclass(slots=True)
class PerceptionDecision:
    """单个联系人的需求感知判定结果（覆盖 R1–R8）。"""

    person_id: int
    nickname: str
    status: str  # emit | silent_watch | cooldown | maintain | dormant
    # T1_CARE|T2_OPENING|T2_POST_CARE|T2_ADVICE|T3_INQUIRY|T3_CARE|SILENT_HOLD|MAINTAIN|NONE
    action: str
    tier: str | None = None  # T1 | T2 | T3 | None
    next_state: str = "active"  # active | silent_watch | cooldown | expired
    reason_code: str | None = None
    recheck_on: date | None = None
    ignore_streak: int = 0
    cooldown_until: date | None = None
    cooldown_reset: bool = False
    source_fact_id: int | None = None
    signal_role: str | None = None
    headline: str = ""
    suggestion: str = ""
    reasons: list[str] = field(default_factory=list)
    script: str = ""
    degraded: bool = False
    high_turn_conflict: bool = False
    temp_score: int | None = None
    temp_trend: int | None = None
    recency_hours: float = 0.0
    inactive_days: int | None = None
    allow_push: bool = False
    inquiry_prompt: str | None = None
    rules_hit: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ── 工具函数 ───────────────────────────────────────────────────────────


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def is_calendar_event_protected(event_type: str) -> bool:
    """R4/R5 日历硬隔离：固定日期事件永久不受需求感知/静默观察拦截。"""
    return event_type in PROTECTED_CALENDAR_EVENT_TYPES


def cooldown_days_for_ignores(ignore_streak: int) -> int:
    """§4 / §12 #2 连续忽略降频：1 次冷 7 天，≥2 次冷 14 天。"""
    if ignore_streak <= 0:
        return 0
    if ignore_streak == 1:
        return IGNORE_1_COOLDOWN_DAYS
    return IGNORE_2_COOLDOWN_DAYS


def resolve_occurred_at(
    *,
    min_said_at: datetime | None = None,
    captured_at: datetime | None = None,
    last_confirmed_at: datetime | None = None,
    created_at: datetime | None = None,
    fallback_date: date | None = None,
) -> datetime:
    """R3 真实时间锚点：chat_segments.said_at > captured_at > last_confirmed_at > created_at。"""
    for candidate in (min_said_at, captured_at, last_confirmed_at, created_at):
        utc_dt = _to_utc(candidate)
        if utc_dt is not None:
            return utc_dt
    ref = fallback_date or local_today()
    return datetime(ref.year, ref.month, ref.day, tzinfo=UTC)


def classify_fact_rule(
    category: str,
    content: str,
    *,
    layer: str | None = None,
    age_days: int = 0,
) -> str | None:
    """R2 确定性 4 类场景分类（含词表兜底与礼貌敷衍排除表）。"""
    text_val = (content or "").strip()
    if not text_val:
        return None
    cat = (category or "").strip().lower()
    lyr = (layer or "").strip().lower()

    # 1) mood 直接归入 S1 emotional_care
    if cat == "mood":
        return "emotional_care"

    # 2) situation 先判负面求助/吐槽（防把「陪床崩溃/催退款」误判成普通忙事）
    if cat == "situation":
        if any(kw in text_val for kw in _S1_EMOTIONAL_KEYWORDS):
            return "emotional_care"
        if any(kw in text_val for kw in _S2_BUSY_KEYWORDS):
            return "busy_hold"

    # 3) preference 且 <=21 天且命中求购/参谋词 → S3 advice_seek
    if cat == "preference" and age_days <= S3_MAX_AGE_DAYS:
        if any(kw in text_val for kw in _S3_ADVICE_KEYWORDS):
            return "advice_seek"

    # 4) 开放态度/社交台阶（强制排除礼貌告别敷衍语，CE-04）
    if lyr == "attitude" or any(kw in text_val for kw in _S4_OPENING_KEYWORDS):
        if any(close in text_val for close in _S4_POLITE_CLOSE_EXCLUSIONS):
            return None
        if any(kw in text_val for kw in _S4_OPENING_KEYWORDS):
            return "social_opening"

    return None


def classify_signal_lifecycle(
    role: str,
    age_days: int,
    today: date,
    *,
    ends_at: date | None = None,
) -> str:
    """R3 生命周期状态判定（S2 含 ends_at + 1..7d 事后关心窗，无 ends_at 回退 30+7 天）。"""
    if age_days < 0:
        return "expired"
    if role == "emotional_care":
        return "active" if age_days <= S1_MAX_AGE_DAYS else "expired"
    if role == "busy_hold":
        if ends_at is not None:
            if today <= ends_at:
                return "active_busy"
            days_after = (today - ends_at).days
            return "post_event_care" if 1 <= days_after <= S2_POST_CARE_DAYS else "expired"
        if age_days <= S2_FALLBACK_ACTIVE_DAYS:
            return "active_busy"
        if age_days <= S2_FALLBACK_ACTIVE_DAYS + S2_POST_CARE_DAYS:
            return "post_event_care"
        return "expired"
    if role == "advice_seek":
        return "active" if age_days <= S3_MAX_AGE_DAYS else "expired"
    if role == "social_opening":
        return "active" if age_days <= S4_MAX_AGE_DAYS else "expired"
    return "expired"


def extract_signals(
    facts: Sequence[FactInput],
    today: date,
) -> list[PerceptionSignal]:
    """仅消费 `status == 'confirmed'` 事实（严格过滤 pending/rejected/revoked）。"""
    signals: list[PerceptionSignal] = []
    for fact in facts:
        # 零信任门控：严禁消费 pending / rejected / revoked
        if fact.status != "confirmed":
            continue
        occurred_at = resolve_occurred_at(
            min_said_at=fact.min_said_at,
            captured_at=fact.captured_at,
            last_confirmed_at=fact.last_confirmed_at,
            created_at=fact.created_at,
            fallback_date=today,
        )
        age_days = (today - occurred_at.date()).days

        role: str | None = None
        source_rule = "keyword"
        raw_scene_role = (fact.scene_role or "").strip().lower() if fact.scene_role else ""
        if raw_scene_role == "none":
            continue
        if raw_scene_role in VALID_SCENE_ROLES:
            role = raw_scene_role
            source_rule = "scene_role"
        else:
            role = classify_fact_rule(
                fact.category, fact.content, layer=fact.layer, age_days=age_days
            )
        if role is None:
            continue

        lifecycle = classify_signal_lifecycle(role, age_days, today, ends_at=fact.ends_at)
        if lifecycle == "expired":
            continue
        signals.append(
            PerceptionSignal(
                role=role,
                lifecycle=lifecycle,
                fact_id=fact.id,
                content=(fact.content or "").strip(),
                occurred_at=occurred_at,
                age_days=age_days,
                ends_at=fact.ends_at,
                source_rule=source_rule,
            )
        )
    signals.sort(key=lambda s: s.occurred_at, reverse=True)
    return signals


# ── §11 越界黑名单词后置校验器 & 安全降级模板 ─────────────────────────

_ADVICE_TABOO_NEGATION_PREFIX = (
    r"(?:避开|避免(?:使用|接触)?|远离|不要送|不要提|不要带|不要加|不要放|不要选|不要买|不要聊|不要吃|不要喝|"
    r"别送|别提|别带|别加|别放|别选|别买|别聊|别吃|别喝|别触碰|"
    r"不送|不提|不带|不加|不放|不选|不买|不聊|不吃|不喝|不触碰|"
    r"不含(?:任何)?|不带(?:任何)?|不放|不加|切忌|忌食|忌用|忌口|无添加|无需|免去|去掉|去除)"
    r"(?:含|带|有|任何)?"
)


def validate_output_text(
    text_blob: str,
    *,
    taboos: Sequence[str] = (),
    tier: str | None = None,
    action: str | None = None,
    high_turn_conflict: bool = False,
) -> tuple[bool, list[str]]:
    """后置校验生成话术/建议是否触发黑名单词、金额对比、越界推销或禁忌碰撞。"""
    blob = (text_blob or "").strip()
    if not blob:
        return True, []

    violations: list[str] = []
    for word in _FORBIDDEN_BLAME_WORDS:
        if word in blob:
            violations.append("forbidden_blame_word")
            break
    for word in _FORBIDDEN_HARD_SELL_WORDS:
        if word in blob:
            violations.append("forbidden_hard_sell_word")
            break
    if _AMOUNT_COMPARISON_RE.search(blob):
        violations.append("forbidden_amount_comparison")
    if tier == "T1" or action == "T1_CARE":
        for word in _FORBIDDEN_T1_COMMERCE_WORDS:
            if word in blob:
                violations.append("forbidden_t1_commerce")
                break
    if high_turn_conflict:
        for word in _FORBIDDEN_BANTER_PRAISE_WORDS:
            if word in blob:
                violations.append("forbidden_banter_praise")
                break
    if taboos:
        taboo_check_blob = blob
        terms = product_guard._extract_taboo_terms(taboos)
        expanded_terms: list[str] = []
        for term in terms:
            expanded_terms.append(term)
            if term.endswith("过敏") and len(term) > 2:
                expanded_terms.append(term[:-2])
        if expanded_terms:
            pattern_terms = "|".join(
                re.escape(t) for t in sorted(set(expanded_terms), key=len, reverse=True)
            )
            taboo_check_blob = re.sub(
                f"{_ADVICE_TABOO_NEGATION_PREFIX}(?:{pattern_terms})",
                "",
                taboo_check_blob,
                flags=re.IGNORECASE,
            )
        if product_guard.violates_taboo(taboo_check_blob, "", [], taboos, []):
            violations.append("forbidden_taboo_collision")
    return len(violations) == 0, violations


def safe_degraded_card(
    *,
    nickname: str,
    fact_content: str,
    occurred_date: date | None = None,
    tier: str | None = None,
    action: str | None = None,
) -> dict[str, Any]:
    """话术失败或命中黑名单词时的安全降级模板（绝不编造、绝不越界）。"""
    date_prefix = f"{occurred_date:%m-%d} " if occurred_date is not None else ""
    snippet = (fact_content or "近期有变化").strip()[:60]
    if tier == "T1" or action == "T1_CARE":
        return {
            "headline": f"{nickname}近期有情绪/近况需要关心",
            "suggestion": "先轻声问候接住情绪，不提任何业务或产品。",
            "reasons": [f"因为 {date_prefix}确认记录：{snippet}"],
            "script": "",
            "degraded": True,
        }
    if action == "T3_CARE":
        return {
            "headline": f"{nickname}可能只是最近偏忙，可以轻量问候一句",
            "suggestion": "也许只是忙，发一句不带压力的日常关心即可，不用强行找话题。",
            "reasons": [f"因为 {date_prefix}观察到：{snippet}"],
            "script": f"{nickname}，最近忙不忙呀？有空再聊，先顾好自己就行～",
            "degraded": True,
        }
    return {
        "headline": f"{nickname}有值得留意的近况",
        "suggestion": (
            f"{nickname} 近期提过「{snippet}」，今天可轻量关心一句（无推荐话术，请先看原图依据）。"
        ),
        "reasons": [f"因为 {date_prefix}记录：{snippet}"],
        "script": "",
        "degraded": True,
    }


def build_gentle_t3_care(nickname: str, *, today: date | None = None) -> dict[str, Any]:
    """§12 #1 用户点「不是（没在忙）」后产出的温和 T3「去关心一句」建议与自然话术。"""
    ref = today or local_today()
    headline = f"{nickname}可能近况有点变化，可以去关心一句"
    suggestion = (
        "既然不是单纯忙事，也许只是最近没顾上聊，适合发一句轻松、不带压力的关心，不提买卖。"
    )
    script = f"{nickname}，好几天没聊啦，你最近状态怎么样？也许你忙着顾事呢，方便的时候再聊～"
    reasons = [f"因为 {ref:%m-%d} 你确认对方目前并非在忙特定事务，且近期互动温度明显下降"]
    ok, _ = validate_output_text(f"{headline} {suggestion} {script}", tier="T3", action="T3_CARE")
    if not ok:
        return safe_degraded_card(
            nickname=nickname,
            fact_content="近期互动减少，你确认对方并非在忙",
            occurred_date=ref,
            tier="T3",
            action="T3_CARE",
        )
    return {
        "headline": headline,
        "suggestion": suggestion,
        "reasons": reasons,
        "script": script,
        "degraded": False,
    }


# ── 核心纯规则判定（R1–R8 全量可执行）─────────────────────────────────


def _direction_from_trend(temp_score: int | None, temp_trend: int | None) -> str:
    if temp_score is None or temp_trend is None:
        return "unknown"
    if temp_trend >= TREND_UP_RECHECK:
        return "up"
    if temp_trend <= TREND_DOWN_THRESHOLD:
        return "down"
    return "flat"


def _is_same_fact_cooling(
    state_in: PerceptionStateInput,
    fact_id: int | None,
    today: date,
) -> bool:
    """§4 同事实 7 天冷却判定。"""
    if fact_id is None or state_in.source_fact_id != fact_id or state_in.last_notified_at is None:
        return False
    notified_date = _to_utc(state_in.last_notified_at)
    if notified_date is None:
        return False
    return 0 <= (today - notified_date.date()).days < FACT_COOLDOWN_DAYS


def _is_person_cooling(state_in: PerceptionStateInput, today: date) -> bool:
    if state_in.cooldown_until is None:
        return False
    return today <= state_in.cooldown_until


def evaluate_person_perception(
    *,
    person_id: int,
    nickname: str,
    today: date,
    last_active_date: date | None,
    facts: Sequence[FactInput],
    temp_score: int | None = None,
    temp_trend: int | None = None,
    declining_factors: int = 0,
    prev_state: PerceptionStateInput | None = None,
    taboos: Sequence[str] = (),
    recent_avg_turns: float = 0.0,
    recent_days_since_turns: int | None = None,
    has_new_interaction: bool = False,
) -> PerceptionDecision:
    """纯规则计算单个联系人的需求感知结果（覆盖 R1–R8 与 CE-01 ~ CE-12）。"""
    state_in = prev_state or PerceptionStateInput()
    direction = _direction_from_trend(temp_score, temp_trend)
    ignore_streak = state_in.ignore_streak
    cooldown_until = state_in.cooldown_until
    cooldown_reset = False
    rules_hit: list[str] = []

    # CE-12：新有效互动入库立即清零冷却与连续忽略
    if has_new_interaction and (ignore_streak > 0 or cooldown_until is not None):
        ignore_streak = 0
        cooldown_until = None
        cooldown_reset = True
        state_in = PerceptionStateInput(
            state="active",
            source_fact_id=None,
            reason_code="manual_reset",
            recheck_on=None,
            ignore_streak=0,
            cooldown_until=None,
            last_notified_at=state_in.last_notified_at,
            last_responded_at=state_in.last_responded_at,
        )
        rules_hit.append("R8_COOLDOWN_RESET")

    # R1：60 天硬静默门控
    inactive_days: int | None = None
    if last_active_date is not None:
        inactive_days = max(0, (today - last_active_date).days)
    is_dormant = last_active_date is None or (
        inactive_days is not None and inactive_days > HARD_SILENCE_DAYS
    )
    if is_dormant:
        rules_hit.append("R1_DORMANT_60D")
        return PerceptionDecision(
            person_id=person_id,
            nickname=nickname,
            status="dormant",
            action="NONE",
            next_state="expired",
            reason_code="dormant_60d",
            ignore_streak=ignore_streak,
            cooldown_until=cooldown_until,
            cooldown_reset=cooldown_reset,
            temp_score=temp_score,
            temp_trend=temp_trend,
            inactive_days=inactive_days,
            allow_push=False,
            rules_hit=rules_hit,
        )

    # R2 & R3：仅读取 confirmed 信号（严滤 pending/rejected/revoked）
    signals = extract_signals(facts, today)
    s1_list = [s for s in signals if s.role == "emotional_care" and s.lifecycle == "active"]
    s2_busy = [s for s in signals if s.role == "busy_hold" and s.lifecycle == "active_busy"]
    s2_post = [s for s in signals if s.role == "busy_hold" and s.lifecycle == "post_event_care"]
    s3_list = [s for s in signals if s.role == "advice_seek" and s.lifecycle == "active"]
    s4_list = [s for s in signals if s.role == "social_opening" and s.lifecycle == "active"]

    # R4 高轮次互怼/争执保护（CE-05）
    has_conflict_text = any(
        any(kw in f.content for kw in _CONFLICT_KEYWORDS)
        for f in facts
        if f.status == "confirmed"
    )
    high_turn_conflict = (
        recent_avg_turns >= HIGH_TURNS_THRESHOLD
        and (recent_days_since_turns is None or recent_days_since_turns <= HIGH_TURNS_DAYS)
        and has_conflict_text
    )
    if high_turn_conflict:
        rules_hit.append("R4_HIGH_TURN_CONFLICT")

    # R5 冷启动标记（绝不阻断 S1/S2事后/S3/S4）
    if temp_score is None or direction == "unknown":
        rules_hit.append("R5_COLD_START_PASSTHROUGH")

    # R6 静默观察自动重评检查
    was_silent_watch = state_in.state == "silent_watch"
    recheck_triggered = False
    if was_silent_watch:
        if (
            (state_in.recheck_on is not None and state_in.recheck_on <= today)
            or has_new_interaction
            or (temp_trend is not None and temp_trend >= TREND_UP_RECHECK)
        ):
            recheck_triggered = True
            rules_hit.append("R7_SILENT_RECHECK")

    def _finalize_emit(
        *,
        action: str,
        tier: str,
        sig: PerceptionSignal | None,
        headline: str,
        suggestion: str,
        reasons: list[str],
        script: str,
        inquiry_prompt: str | None = None,
        allow_push: bool = True,
    ) -> PerceptionDecision:
        combined = f"{headline} {suggestion} {script}"
        valid, violations = validate_output_text(
            combined,
            taboos=taboos,
            tier=tier,
            action=action,
            high_turn_conflict=high_turn_conflict,
        )
        degraded = False
        if not valid or not reasons:
            logger.warning(
                "perception output degraded person_id=%s rule_id=%s action=%s",
                person_id,
                ",".join(violations) or "missing_reasons",
                action,
            )
            fallback = safe_degraded_card(
                nickname=nickname,
                fact_content=sig.content if sig else "近期互动变化",
                occurred_date=sig.occurred_at.date() if sig else today,
                tier=tier,
                action=action,
            )
            headline = fallback["headline"]
            suggestion = fallback["suggestion"]
            reasons = fallback["reasons"]
            script = fallback["script"]
            degraded = True

        recency_hours = 0.0
        if sig is not None:
            now_utc = datetime.now(UTC)
            if today == local_today():
                ref_dt = now_utc
            else:
                ref_dt = datetime(today.year, today.month, today.day, 23, 59, 59, tzinfo=UTC)
            recency_hours = max(0.0, (ref_dt - sig.occurred_at).total_seconds() / 3600.0)

        return PerceptionDecision(
            person_id=person_id,
            nickname=nickname,
            status="emit",
            action=action,
            tier=tier,
            next_state="active",
            reason_code=None,
            recheck_on=None,
            ignore_streak=ignore_streak,
            cooldown_until=cooldown_until,
            cooldown_reset=cooldown_reset,
            source_fact_id=sig.fact_id if sig else None,
            signal_role=sig.role if sig else None,
            headline=headline,
            suggestion=suggestion,
            reasons=reasons[:5],
            script=script,
            degraded=degraded,
            high_turn_conflict=high_turn_conflict,
            temp_score=temp_score,
            temp_trend=temp_trend,
            recency_hours=round(recency_hours, 2),
            inactive_days=inactive_days,
            allow_push=allow_push,
            inquiry_prompt=inquiry_prompt,
            rules_hit=rules_hit,
        )

    # ── R4：S1 情感穿透（最高优先，无视 hold / cooldown / cold_start）──
    if s1_list:
        sig = s1_list[0]
        rules_hit.append("R4_S1_PENETRATE")
        allow_push = sig.age_days < T1_KEEP_DAYS
        return _finalize_emit(
            action="T1_CARE",
            tier="T1",
            sig=sig,
            headline=f"{nickname}近期有情绪/近况吐槽，优先安慰一句",
            suggestion="先接住对方情绪、表达理解，绝不顺手推商品或谈生意。",
            reasons=[f"因为 {sig.occurred_at:%m-%d} 确认记录：{sig.content[:60]}"],
            script=f"{nickname}，看到你提到最近有点不容易，先别扛着太累，需要聊聊随时找我。",
            allow_push=allow_push,
        )

    # 若处于用户主动确认的静默观察且未到重评日（非 S1 不打扰）
    if (
        was_silent_watch
        and not recheck_triggered
        and state_in.reason_code == "user_confirmed_busy"
    ):
        rules_hit.append("R7_KEEP_SILENT_WATCH")
        return PerceptionDecision(
            person_id=person_id,
            nickname=nickname,
            status="silent_watch",
            action="SILENT_HOLD",
            next_state="silent_watch",
            reason_code=state_in.reason_code,
            recheck_on=state_in.recheck_on,
            ignore_streak=ignore_streak,
            cooldown_until=cooldown_until,
            cooldown_reset=cooldown_reset,
            source_fact_id=state_in.source_fact_id,
            high_turn_conflict=high_turn_conflict,
            temp_score=temp_score,
            temp_trend=temp_trend,
            inactive_days=inactive_days,
            allow_push=False,
            rules_hit=rules_hit,
        )

    # R8：非 S1 条目检查个人冷却期
    if cooldown_until is not None and today <= cooldown_until:
        rules_hit.append("R8_PERSON_COOLDOWN")
        return PerceptionDecision(
            person_id=person_id,
            nickname=nickname,
            status="cooldown",
            action="NONE",
            next_state="cooldown",
            reason_code="cooldown",
            ignore_streak=ignore_streak,
            cooldown_until=cooldown_until,
            cooldown_reset=cooldown_reset,
            source_fact_id=state_in.source_fact_id,
            high_turn_conflict=high_turn_conflict,
            temp_score=temp_score,
            temp_trend=temp_trend,
            inactive_days=inactive_days,
            allow_push=False,
            rules_hit=rules_hit,
        )

    # ── R4：S4 社交台阶覆写（14 天内开放台阶覆盖行为下降）──
    if s4_list:
        sig = s4_list[0]
        if not _is_same_fact_cooling(state_in, sig.fact_id, today):
            rules_hit.append("R4_S4_OPENING")
            return _finalize_emit(
                action="T2_OPENING",
                tier="T2",
                sig=sig,
                headline=f"{nickname}留了社交台阶，适合顺势打个招呼",
                suggestion="顺着对方之前的开放表态轻量联系，聊近况即可。",
                reasons=[f"因为 {sig.occurred_at:%m-%d} 对方表示：{sig.content[:60]}"],
                script=f"{nickname}，想起你前阵子说有空随时聊，最近忙完没有？",
            )
        rules_hit.append("R8_FACT_COOLDOWN")

    # ── R3：S2 事后 7 天关心窗（cold start 亦直通）──
    if s2_post:
        sig = s2_post[0]
        if not _is_same_fact_cooling(state_in, sig.fact_id, today):
            rules_hit.append("R3_S2_POST_CARE")
            return _finalize_emit(
                action="T2_POST_CARE",
                tier="T2",
                sig=sig,
                headline=f"{nickname}之前忙的事刚告一段落，适合事后问候",
                suggestion="轻声问一句进展和休息情况，不要急着切入产品。",
                reasons=[
                    f"因为 {sig.occurred_at:%m-%d} 提及：{sig.content[:60]}（现已进入事后关心窗）"
                ],
                script=f"{nickname}，前阵子那件事应该告一段落了吧？总算能歇口气，最近还好吗？",
            )
        rules_hit.append("R8_FACT_COOLDOWN")

    # ── R5 / R6：温度趋势判定 ──
    if direction in ("unknown", "up", "flat"):
        if s3_list:
            sig = s3_list[0]
            if not _is_same_fact_cooling(state_in, sig.fact_id, today):
                rules_hit.append("R6_S3_ADVICE")
                return _finalize_emit(
                    action="T2_ADVICE",
                    tier="T2",
                    sig=sig,
                    headline=f"{nickname}有选礼/挑款需求，像朋友一样帮参谋",
                    suggestion="只给实用参考与避坑建议，不催单不谈成交。",
                    reasons=[f"因为 {sig.occurred_at:%m-%d} 提到：{sig.content[:60]}"],
                    script=f"{nickname}，想起你前两天在找合适款，我帮你留意了几个方向，有空发你参考下。",
                )
            rules_hit.append("R8_FACT_COOLDOWN")
        rules_hit.append("R6_MAINTAIN")
        return PerceptionDecision(
            person_id=person_id,
            nickname=nickname,
            status="maintain",
            action="MAINTAIN",
            next_state="active",
            ignore_streak=ignore_streak,
            cooldown_until=cooldown_until,
            cooldown_reset=cooldown_reset,
            high_turn_conflict=high_turn_conflict,
            temp_score=temp_score,
            temp_trend=temp_trend,
            inactive_days=inactive_days,
            allow_push=False,
            rules_hit=rules_hit,
        )

    # direction == "down"
    if s2_busy:
        sig = s2_busy[0]
        recheck_on = (
            sig.ends_at + timedelta(days=1)
            if sig.ends_at is not None
            else sig.occurred_at.date() + timedelta(days=BUSY_FALLBACK_RECHECK_DAYS)
        )
        rules_hit.append("R6_BUSY_HOLD")
        return PerceptionDecision(
            person_id=person_id,
            nickname=nickname,
            status="silent_watch",
            action="SILENT_HOLD",
            next_state="silent_watch",
            reason_code="busy_hold",
            recheck_on=recheck_on,
            ignore_streak=ignore_streak,
            cooldown_until=cooldown_until,
            cooldown_reset=cooldown_reset,
            source_fact_id=sig.fact_id,
            signal_role="busy_hold",
            reasons=[f"因为 {sig.occurred_at:%m-%d} 记录正在经历忙事：{sig.content[:60]}"],
            high_turn_conflict=high_turn_conflict,
            temp_score=temp_score,
            temp_trend=temp_trend,
            inactive_days=inactive_days,
            allow_push=False,
            rules_hit=rules_hit,
        )

    # R7：未知原因显著降温的主动确认卡（必须无有效 S1/S2/S3/S4 信号）
    has_any_active = bool(s1_list or s2_busy or s2_post or s3_list or s4_list)
    if (
        not has_any_active
        and declining_factors >= ALERT_MIN_DECLINING_FACTORS
        and temp_trend is not None
        and temp_trend <= -ALERT_MIN_DROP
    ):
        rules_hit.append("R7_ACTIVE_INQUIRY")
        drop = abs(int(temp_trend))
        return _finalize_emit(
            action="T3_INQUIRY",
            tier="T3",
            sig=None,
            headline=f"{nickname}最近是不是在忙什么事？",
            suggestion="先点选确认：在忙则进静默观察不打扰，不在忙则给出温和关心建议。",
            reasons=[
                f"因为近 30 天有 {declining_factors} 项指标下降、"
                f"温度累计变化 -{drop} 分，档案里暂无近期近况（也许只是忙）"
            ],
            script="",
            inquiry_prompt="他最近是不是在忙什么事？",
        )

    rules_hit.append("R6_MAINTAIN")
    return PerceptionDecision(
        person_id=person_id,
        nickname=nickname,
        status="maintain",
        action="MAINTAIN",
        next_state="active",
        ignore_streak=ignore_streak,
        cooldown_until=cooldown_until,
        cooldown_reset=cooldown_reset,
        high_turn_conflict=high_turn_conflict,
        temp_score=temp_score,
        temp_trend=temp_trend,
        inactive_days=inactive_days,
        allow_push=False,
        rules_hit=rules_hit,
    )


def sort_perception_items(items: Sequence[PerceptionDecision]) -> list[PerceptionDecision]:
    """R8 分档排序：T1 > T2 > T3；同档按信号更近、温度更高排序。"""
    return sorted(
        items,
        key=lambda d: (
            TIER_RANK.get(d.tier or "", 99),
            d.recency_hours,
            -(d.temp_score or 0),
            d.person_id,
        ),
    )


def build_push_batches(
    items: Sequence[PerceptionDecision],
    *,
    t2_t3_digest_threshold: int = DIGEST_T2T3_THRESHOLD,
) -> dict[str, Any]:
    """§12 #3 外推打包策略：T1 逐条 + T2/T3 超 2 条合并为 1 条晨报摘要，今日页全量可见。"""
    ordered = sort_perception_items([it for it in items if it.status == "emit"])
    pushable = [it for it in ordered if it.allow_push]

    t1_direct = [it for it in pushable if it.tier == "T1"]
    t2_t3 = [it for it in pushable if it.tier in ("T2", "T3")]

    t2_t3_direct: list[PerceptionDecision] = []
    digest: dict[str, Any] | None = None
    if len(t2_t3) <= t2_t3_digest_threshold:
        t2_t3_direct = t2_t3
    else:
        lines = [f"· [{it.tier}] {it.headline}" for it in t2_t3]
        digest = {
            "kind": "morning_digest",
            "title": f"今日关系关心摘要（共 {len(t2_t3)} 位）",
            "body": "\n".join(lines),
            "item_count": len(t2_t3),
            "person_ids": [it.person_id for it in t2_t3],
        }

    return {
        "today_all": [it.to_dict() for it in ordered],
        "t1_direct": [it.to_dict() for it in t1_direct],
        "t2_t3_direct": [it.to_dict() for it in t2_t3_direct],
        "digest": digest,
        "external_message_count": len(t1_direct) + len(t2_t3_direct) + (1 if digest else 0),
    }


def apply_inquiry_response(
    prev_state: PerceptionStateInput,
    *,
    person_id: int,
    nickname: str,
    answer: str,
    today: date,
) -> tuple[PerceptionStateInput, dict[str, Any]]:
    """纯函数处理 §12 #1 主动确认卡反馈（供单测与 DB service 共用）。"""
    norm = (answer or "").strip().lower()
    if norm not in VALID_RESPOND_ANSWERS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "不支持的响应选项",
            status_code=400,
            detail={"allowed": sorted(VALID_RESPOND_ANSWERS)},
        )
    now = datetime.now(UTC)

    if norm in ("busy", "yes"):
        updated = PerceptionStateInput(
            state="silent_watch",
            source_fact_id=prev_state.source_fact_id,
            reason_code="user_confirmed_busy",
            recheck_on=today + timedelta(days=INQUIRY_RECHECK_DAYS),
            ignore_streak=0,
            cooldown_until=None,
            last_notified_at=prev_state.last_notified_at,
            last_responded_at=now,
        )
        return updated, {
            "person_id": person_id,
            "answer": "busy",
            "state": updated.state,
            "recheck_on": updated.recheck_on.isoformat() if updated.recheck_on else None,
            "t3_care": None,
        }

    if norm in ("not_busy", "no"):
        updated = PerceptionStateInput(
            state="active",
            source_fact_id=None,
            reason_code="manual_reset",
            recheck_on=None,
            ignore_streak=0,
            cooldown_until=None,
            last_notified_at=prev_state.last_notified_at,
            last_responded_at=now,
        )
        t3_card = build_gentle_t3_care(nickname, today=today)
        return updated, {
            "person_id": person_id,
            "answer": "not_busy",
            "state": updated.state,
            "action": "T3_CARE",
            "tier": "T3",
            "t3_care": t3_card,
        }

    if norm in ("done", "to_todo"):
        updated = PerceptionStateInput(
            state="active",
            source_fact_id=prev_state.source_fact_id,
            reason_code="manual_reset",
            recheck_on=None,
            ignore_streak=0,
            cooldown_until=None,
            last_notified_at=prev_state.last_notified_at,
            last_responded_at=now,
        )
        return updated, {
            "person_id": person_id,
            "answer": norm,
            "state": updated.state,
            "ignore_streak": 0,
            "t3_care": None,
        }

    # norm == "ignore"
    new_streak = prev_state.ignore_streak + 1
    cd_days = cooldown_days_for_ignores(new_streak)
    updated = PerceptionStateInput(
        state="cooldown",
        source_fact_id=prev_state.source_fact_id,
        reason_code="cooldown",
        recheck_on=today + timedelta(days=cd_days),
        ignore_streak=new_streak,
        cooldown_until=today + timedelta(days=cd_days),
        last_notified_at=prev_state.last_notified_at,
        last_responded_at=now,
    )
    return updated, {
        "person_id": person_id,
        "answer": "ignore",
        "state": updated.state,
        "ignore_streak": new_streak,
        "cooldown_until": updated.cooldown_until.isoformat() if updated.cooldown_until else None,
        "t3_care": None,
    }


# ── 数据库交互层（RLS 自动隔离，严禁写 where user_id）────────────────


async def _load_person_fact_inputs(
    session: AsyncSession,
    person_id: int,
) -> list[FactInput]:
    """仅读取 `status == 'confirmed'` 事实（过滤 pending/rejected/revoked），并关联 `said_at`。"""
    facts = list(
        (
            await session.execute(
                select(Fact).where(Fact.person_id == person_id, Fact.status == "confirmed")
            )
        )
        .scalars()
        .all()
    )
    if not facts:
        return []
    source_ids = [
        int(f.source_id)
        for f in facts
        if f.source_type in {"screenshot", "text", "audio"} and f.source_id is not None
    ]
    said_by_input: dict[int, datetime] = {}
    if source_ids:
        rows = (
            await session.execute(
                select(ChatSegment.raw_input_id, func.min(ChatSegment.said_at))
                .where(
                    ChatSegment.raw_input_id.in_(source_ids),
                    ChatSegment.said_at.is_not(None),
                )
                .group_by(ChatSegment.raw_input_id)
            )
        ).all()
        for raw_id, min_said in rows:
            if min_said is not None:
                said_by_input[int(raw_id)] = _to_utc(min_said) or min_said

    out: list[FactInput] = []
    for f in facts:
        min_said = (
            said_by_input.get(int(f.source_id))
            if f.source_type in {"screenshot", "text", "audio"} and f.source_id is not None
            else None
        )
        out.append(
            FactInput(
                id=f.id,
                category=f.category,
                content=f.content,
                status=f.status,
                layer=f.layer,
                scene_role=getattr(f, "scene_role", None),
                ends_at=getattr(f, "ends_at", None),
                captured_at=f.captured_at,
                last_confirmed_at=f.last_confirmed_at,
                created_at=f.created_at,
                source_id=f.source_id,
                min_said_at=min_said,
            )
        )
    return out


async def _load_last_active_date(
    session: AsyncSession,
    person_id: int,
) -> tuple[date | None, datetime | None]:
    max_said = (
        await session.execute(
            select(func.max(ChatSegment.said_at)).where(
                ChatSegment.person_id == person_id,
                ChatSegment.said_at.is_not(None),
            )
        )
    ).scalar_one_or_none()
    max_raw = (
        await session.execute(
            select(func.max(RawInput.created_at)).where(
                RawInput.person_id == person_id,
                RawInput.status == "done",
            )
        )
    ).scalar_one_or_none()
    candidates = [dt for dt in (_to_utc(max_said), _to_utc(max_raw)) if dt is not None]
    if not candidates:
        return None, None
    latest_dt = max(candidates)
    return latest_dt.date(), _to_utc(max_raw)


async def _load_state_row(
    session: AsyncSession,
    person_id: int,
) -> PerceptionState | None:
    return (
        await session.execute(
            select(PerceptionState).where(PerceptionState.person_id == person_id)
        )
    ).scalar_one_or_none()


async def _upsert_state(
    session: AsyncSession,
    *,
    user_id: int,
    person_id: int,
    state_in: PerceptionStateInput,
) -> None:
    now = datetime.now(UTC)
    payload = {
        "user_id": user_id,
        "person_id": person_id,
        "state": state_in.state,
        "source_fact_id": state_in.source_fact_id,
        "reason_code": state_in.reason_code,
        "recheck_on": state_in.recheck_on,
        "ignore_streak": max(0, state_in.ignore_streak),
        "cooldown_until": state_in.cooldown_until,
        "last_notified_at": state_in.last_notified_at,
        "last_responded_at": state_in.last_responded_at,
        "updated_at": now,
    }
    await session.execute(
        insert(PerceptionState)
        .values(**payload)
        .on_conflict_do_update(
            index_elements=["person_id"],
            set_={
                key: payload[key]
                for key in (
                    "state",
                    "source_fact_id",
                    "reason_code",
                    "recheck_on",
                    "ignore_streak",
                    "cooldown_until",
                    "last_notified_at",
                    "last_responded_at",
                    "updated_at",
                )
            },
        )
    )
    await session.commit()


async def _load_recent_turn_stats(
    session: AsyncSession,
    person_id: int,
    today: date,
) -> tuple[float, int | None]:
    """统计近 7 天会话平均轮次与最近会话距今天数，供 R4 高轮次互怼保护（CE-05）使用。"""
    window_start = datetime.combine(
        today - timedelta(days=HIGH_TURNS_DAYS), datetime.min.time(), tzinfo=UTC
    )
    rows = (
        await session.execute(
            select(
                ChatSegment.raw_input_id,
                func.count(ChatSegment.id),
                func.max(ChatSegment.said_at),
            )
            .where(
                ChatSegment.person_id == person_id,
                ChatSegment.said_at.is_not(None),
                ChatSegment.said_at >= window_start,
            )
            .group_by(ChatSegment.raw_input_id)
        )
    ).all()
    if not rows:
        return 0.0, None
    turn_counts = [int(cnt or 0) for _, cnt, _ in rows]
    latest_dates = [_to_utc(dt).date() for _, _, dt in rows if _to_utc(dt) is not None]
    avg_turns = sum(turn_counts) / len(turn_counts)
    days_since = max(0, (today - max(latest_dates)).days) if latest_dates else None
    return avg_turns, days_since


async def evaluate_person(
    session: AsyncSession,
    user_id: int,
    person_id: int,
    *,
    today: date | None = None,
    persist_state: bool = False,
) -> PerceptionDecision:
    """从数据库读取单人数据并执行 R1–R8 需求感知判定。"""
    ref = today or local_today()
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    rel = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    snap = (
        await session.execute(
            select(TemperatureSnapshot)
            .where(TemperatureSnapshot.person_id == person_id, TemperatureSnapshot.day <= ref)
            .order_by(TemperatureSnapshot.day.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    state_row = await _load_state_row(session, person_id)
    prev_state = (
        PerceptionStateInput(
            state=state_row.state,
            source_fact_id=state_row.source_fact_id,
            reason_code=state_row.reason_code,
            recheck_on=state_row.recheck_on,
            ignore_streak=state_row.ignore_streak,
            cooldown_until=state_row.cooldown_until,
            last_notified_at=state_row.last_notified_at,
            last_responded_at=state_row.last_responded_at,
        )
        if state_row is not None
        else PerceptionStateInput()
    )
    facts = await _load_person_fact_inputs(session, person_id)
    last_active_date, latest_raw_dt = await _load_last_active_date(session, person_id)
    recent_avg_turns, recent_days_since_turns = await _load_recent_turn_stats(
        session, person_id, ref
    )

    has_new_interaction = False
    if latest_raw_dt is not None and prev_state.last_notified_at is not None:
        notified_utc = _to_utc(prev_state.last_notified_at)
        if notified_utc is not None and latest_raw_dt > notified_utc:
            has_new_interaction = True

    meta = (snap.factors or {}).get("_meta", {}) if snap is not None else {}
    declining_factors = int(meta.get("declining_factors", 0) or 0)
    taboos = list(rel.taboo or []) if rel is not None else []
    for f in facts:
        if f.category == "taboo" and f.content:
            taboos.append(f.content)

    decision = evaluate_person_perception(
        person_id=person_id,
        nickname=person.nickname,
        today=ref,
        last_active_date=last_active_date,
        facts=facts,
        temp_score=snap.score if snap is not None else None,
        temp_trend=snap.trend if snap is not None else None,
        declining_factors=declining_factors,
        prev_state=prev_state,
        taboos=taboos,
        recent_avg_turns=recent_avg_turns,
        recent_days_since_turns=recent_days_since_turns,
        has_new_interaction=has_new_interaction,
    )

    if persist_state:
        next_state_in = PerceptionStateInput(
            state=decision.next_state,
            source_fact_id=decision.source_fact_id,
            reason_code=decision.reason_code,
            recheck_on=decision.recheck_on,
            ignore_streak=decision.ignore_streak,
            cooldown_until=decision.cooldown_until,
            last_notified_at=prev_state.last_notified_at,
            last_responded_at=prev_state.last_responded_at,
        )
        await _upsert_state(session, user_id=user_id, person_id=person_id, state_in=next_state_in)

    return decision


async def list_today_perception(
    session: AsyncSession,
    *,
    user_id: int,
    today: date | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """返回今日全量需求感知（T1 > T2 > T3）、分档计数、静默观察人数与外推打包计划。"""
    ref = today or local_today()
    person_ids = list(
        (
            await session.execute(
                select(Person.id)
                .join(Relationship, Relationship.person_id == Person.id)
                .where(Person.status == "confirmed", Relationship.circle == "core")
                .order_by(Person.id)
            )
        )
        .scalars()
        .all()
    )

    emitted: list[PerceptionDecision] = []
    silent_watch_count = 0
    cooldown_count = 0
    dormant_count = 0

    for pid in person_ids:
        if pid is None:
            continue
        decision = await evaluate_person(session, user_id, int(pid), today=ref, persist_state=False)
        if decision.status == "emit":
            emitted.append(decision)
        elif decision.status == "silent_watch":
            silent_watch_count += 1
        elif decision.status == "cooldown":
            cooldown_count += 1
        elif decision.status == "dormant":
            dormant_count += 1

    all_ordered = sort_perception_items(emitted)
    push_plan = build_push_batches(all_ordered)
    counts_by_tier = {
        "T1": sum(1 for item in all_ordered if item.tier == "T1"),
        "T2": sum(1 for item in all_ordered if item.tier == "T2"),
        "T3": sum(1 for item in all_ordered if item.tier == "T3"),
    }
    ordered = all_ordered[: max(1, min(limit, 50))]
    return {
        "day": ref.isoformat(),
        "items": [item.to_dict() for item in ordered],
        "counts_by_tier": counts_by_tier,
        "silent_watch_count": silent_watch_count,
        "cooldown_count": cooldown_count,
        "dormant_count": dormant_count,
        "push_plan": push_plan,
    }


async def list_silent_watch(
    session: AsyncSession,
    *,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """查询当前处于静默观察队列（silent_watch）的联系人。"""
    ref = today or local_today()
    rows = (
        await session.execute(
            select(PerceptionState, Person.nickname)
            .join(Person, Person.id == PerceptionState.person_id)
            .where(PerceptionState.state == "silent_watch", Person.status == "confirmed")
            .order_by(
                PerceptionState.recheck_on.asc().nulls_last(),
                PerceptionState.person_id.asc(),
            )
        )
    ).all()
    return [
        {
            "person_id": st.person_id,
            "nickname": nickname,
            "state": st.state,
            "reason_code": st.reason_code,
            "source_fact_id": st.source_fact_id,
            "recheck_on": st.recheck_on.isoformat() if st.recheck_on else None,
            "is_due": bool(st.recheck_on is not None and st.recheck_on <= ref),
            "ignore_streak": st.ignore_streak,
            "updated_at": st.updated_at.isoformat() if st.updated_at else None,
        }
        for st, nickname in rows
    ]


async def respond(
    session: AsyncSession,
    *,
    user_id: int,
    person_id: int,
    answer: str,
    today: date | None = None,
) -> dict[str, Any]:
    """处理主动确认卡 / 卡片响应（busy → silent_watch；not_busy → 温和 T3 关心）。"""
    ref = today or local_today()
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    row = await _load_state_row(session, person_id)
    prev = (
        PerceptionStateInput(
            state=row.state,
            source_fact_id=row.source_fact_id,
            reason_code=row.reason_code,
            recheck_on=row.recheck_on,
            ignore_streak=row.ignore_streak,
            cooldown_until=row.cooldown_until,
            last_notified_at=row.last_notified_at,
            last_responded_at=row.last_responded_at,
        )
        if row is not None
        else PerceptionStateInput()
    )
    updated, result = apply_inquiry_response(
        prev,
        person_id=person_id,
        nickname=person.nickname,
        answer=answer,
        today=ref,
    )
    await _upsert_state(session, user_id=user_id, person_id=person_id, state_in=updated)
    logger.info(
        "perception respond person_id=%s answer=%s state=%s",
        person_id,
        answer,
        updated.state,
    )
    return result


async def recompute_all(
    session: AsyncSession,
    user_id: int,
    *,
    today: date | None = None,
) -> dict[str, int]:
    """全量重评核心圈已确认联系人（含到期静默观察自动重评与 60 天沉底归档）。"""
    ref = today or local_today()
    person_ids = list(
        (
            await session.execute(
                select(Person.id)
                .join(Relationship, Relationship.person_id == Person.id)
                .where(Person.status == "confirmed", Relationship.circle == "core")
                .order_by(Person.id)
            )
        )
        .scalars()
        .all()
    )
    stats = {"evaluated": 0, "emit": 0, "silent_watch": 0, "cooldown": 0, "dormant": 0, "failed": 0}
    for pid in person_ids:
        if pid is None:
            continue
        try:
            decision = await evaluate_person(
                session, user_id, int(pid), today=ref, persist_state=True
            )
            stats["evaluated"] += 1
            if decision.status in stats:
                stats[decision.status] += 1
        except Exception as exc:  # noqa: BLE001 — 单人失败不拖垮整批重评
            logger.warning(
                "perception recompute failed person_id=%s error_type=%s",
                pid,
                type(exc).__name__,
            )
            await session.rollback()
            stats["failed"] += 1
    return stats
