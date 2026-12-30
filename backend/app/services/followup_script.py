"""多风格高情商跟进话术生成与采纳反馈服务（v1.3.0 / v2_followup）。

支持三种贴合「向上管理 + 高价值关系」的真实微信跟进风格：
  - `direct`（克制直接）：适合老板 / 领导 / 决策人或明确事由沟通，结论与事由前置、体面省时；
  - `warm`（借事升温）：结合整人综述、近期动态、事实、事件与人情往来自然切入，不推销；
  - `recommend`（带礼 / 推品）：结合人群身份、近况与合规在售品自然带出，无品时提供价值衔接。

硬红线（M4 严格 0 禁忌穿透）：
  1. 商品筛选复用 `product_guard.filter_products_by_guards`（状态/禁忌/预算/防重）；
  2. 最终话术与依据必须通过 `validate_script_zero_taboo` 后置强校验，
     一旦命中显性禁忌词、单字词干或隐性冲突标记，立即回退零禁忌安全兜底并清空不安全依据；
  3. 不 import fastapi，查询走 RLS 不写 `where user_id`，日志零 PII（仅记 person_id/枚举）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Integer, Text, cast, func, literal, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.models.data_hub import TelemetryDailyRollup
from app.models.event import Event
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.memory_v2 import EpisodicMemory
from app.models.person import Person
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.temperature import TemperatureSnapshot
from app.services import product_guard, vision

logger = logging.getLogger(__name__)

FollowupStyle = Literal["direct", "warm", "recommend"]
RequestedStyle = Literal["direct", "warm", "recommend", "both", "all"]
FollowupScene = Literal["icebreak", "report", "thanks", "meet", "gift"]
AdoptAction = Literal["copy", "adopt", "regenerate"]
FallbackReason = Literal[
    "taboo_blocked",
    "missing_variant",
    "no_provider",
    "upstream_error",
    "timeout",
    "empty_output",
    "disabled",
]

PROMPT_VERSION = "v2_followup"
_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / f"{PROMPT_VERSION}.md"

_STYLE_LABELS: dict[FollowupStyle, str] = {
    "direct": "克制直接",
    "warm": "借事升温",
    "recommend": "带礼 / 推品",
}

_SCENE_LABELS: dict[str, str] = {
    "icebreak": "久未联系 / 自然破冰",
    "report": "汇报进展 / 请示决策",
    "thanks": "反馈进展 / 表达致谢",
    "meet": "约见见面 / 请吃饭喝茶",
    "gift": "节前送礼 / 自然推品",
}

_ROLE_LABELS: dict[str, str] = {
    "customer": "大客户",
    "ge_jie": "核心贵人",
    "dealer": "渠道伙伴",
    "supplier": "合作供应商",
    "decision_maker": "核心决策人",
    "end_user": "使用方",
}

_STAGE_LABELS: dict[str, str] = {
    "new": "初识",
    "familiar": "熟悉",
    "core": "核心深交",
    "cold": "近期偏冷",
}

_LEDGER_KIND_LABELS: dict[str, str] = {
    "gift": "送礼",
    "tip": "请客/打赏",
    "order": "合作订单",
    "payment": "款项往来",
    "refund": "退还/结清",
}

_FINAL_GUARD_COPY: dict[FollowupStyle, tuple[str, str]] = {
    "direct": (
        "手头有件事想跟您简短同步下，看您今明两天哪个空档方便，我整理成三句话发您。",
        "安全兜底：先约简短窗口，不碰敏感点",
    ),
    "warm": (
        "刚看到份挺实在的行业资料，想起您之前关注过这类方向，晚点摘录重点发您参考。",
        "安全兜底：用轻价值信息自然破冰",
    ),
    "recommend": (
        "近期如果有商务伴手礼或选品需要，随时告诉我预算和对象，我先帮您筛几个稳妥选项。",
        "安全兜底：顾问式选礼服务，不提及任何受限商品",
    ),
}

_SINGLE_CHAR_TABOO_STEMS = frozenset(
    {"辣", "酒", "甜", "糖", "奶", "虾", "蟹", "鱼", "葱", "姜", "蒜", "烟", "猫", "狗", "茶"}
)
_SINGLE_CHAR_PREFIXES = (
    "绝对不吃",
    "绝对不要",
    "不能吃",
    "不能喝",
    "吃不了",
    "受不了",
    "闻不得",
    "不吃",
    "不喝",
    "不要",
    "忌口",
    "讨厌",
    "过敏",
    "忌",
    "戒",
    "怕",
)
_BIGRAM_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]{2}")

_PROMPT_PLACEHOLDERS = (
    "{nickname}",
    "{role_and_stage}",
    "{temp_and_gap}",
    "{persona_tags}",
    "{summary}",
    "{episodic_summaries}",
    "{safe_facts}",
    "{safe_events}",
    "{recent_ledgers}",
    "{taboos}",
    "{scene_label}",
    "{context_hint}",
    "{prod_desc}",
)
_PLACEHOLDER_RE = re.compile("|".join(re.escape(k) for k in _PROMPT_PLACEHOLDERS))


@dataclass(frozen=True, slots=True)
class _DossierContext:
    """单人跟进话术所需的已清洗上下文快照（无禁忌穿透）。"""

    person_id: int
    nickname: str
    guard: product_guard.PersonGuardContext
    raw_persona_tags: list[str]
    safe_persona_tags: list[str]
    role_and_stage: str
    temp_and_gap: str
    safe_summary: str | None
    episodic_summaries: list[str]
    safe_facts: list[str]
    safe_events: list[str]
    safe_event_titles: list[str]
    recent_ledgers: list[str]


@dataclass(frozen=True, slots=True)
class _ResolvedVariant:
    """经过 LLM/模板解析与终审护栏校验后的单风格结果。"""

    style: FollowupStyle
    text: str
    strategy: str
    evidence_used: list[str]
    source: Literal["llm", "template"]
    fallback_reason: FallbackReason | None
    recommended_product: dict[str, Any] | None


@lru_cache(maxsize=2)
def _load_prompt_template() -> str:
    return _PROMPT_PATH.read_text(encoding="utf-8")


# ── 禁忌零穿透校验 ───────────────────────────────────────────────────


def _extract_strict_taboo_terms(taboos: Sequence[str]) -> list[str]:
    """提取显性禁忌词（含单字强禁忌词干，宁严勿漏）。"""
    terms = list(product_guard._extract_taboo_terms(taboos))
    for raw in taboos:
        text_val = str(raw or "").strip()
        if not text_val:
            continue
        for seg in re.split(r"[，,、；;\s]+", text_val):
            seg = seg.strip()
            if not seg:
                continue
            if len(seg) >= 2 and seg not in terms:
                terms.append(seg)
            if seg.endswith("过敏") and len(seg) > 2:
                stem = seg[:-2].strip()
                if stem.startswith("对于") and len(stem) > 2:
                    stem = stem[2:].strip()
                elif stem.startswith(("对", "于")) and len(stem) > 1:
                    stem = stem[1:].strip()
                if stem and stem not in terms:
                    terms.append(stem)
            for prefix in _SINGLE_CHAR_PREFIXES:
                if seg.startswith(prefix) and len(seg) > len(prefix):
                    rest = seg[len(prefix) :].strip()
                    if len(rest) == 1 and rest in _SINGLE_CHAR_TABOO_STEMS and rest not in terms:
                        terms.append(rest)
                    elif len(rest) >= 2 and rest not in terms:
                        terms.append(rest)
                    break
    return list(dict.fromkeys(t for t in terms if t))


def validate_script_zero_taboo(
    text: str,
    *,
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
) -> tuple[bool, list[str]]:
    """M4 后置严格 0 禁忌穿透校验（不做安全否定剥离，提及雷区词一律拦截）。"""
    raw_low = (text or "").strip().lower()
    if not raw_low:
        return False, ["empty_script"]

    hits: list[str] = []
    for term in _extract_strict_taboo_terms(taboos):
        t_low = term.lower()
        if t_low and t_low in raw_low:
            hits.append(f"explicit:{t_low}")

    profile_blob = ("\n".join(confirmed_contents) + "\n" + "\n".join(taboos)).lower()
    cat_or_preg = ("养猫", "有猫", "猫咪", "宠物猫", "蓝猫", "备孕", "怀孕", "孕妇", "婴儿")
    if any(m in raw_low for m in ("含精油", "精油", "香薰", "扩香")) and (
        product_guard._CAT_OWNER_RE.search(profile_blob)
        or any(pm in profile_blob for pm in cat_or_preg)
    ):
        hits.append("implicit:essential_oil_cat_or_pregnancy")

    for product_markers, profile_markers in product_guard._IMPLICIT_TABOO_RULES:
        if any(pm in profile_blob for pm in profile_markers):
            for marker in product_markers:
                if marker.lower() in raw_low:
                    hits.append(f"implicit:{marker}")
                    break

    if not hits and product_guard.violates_taboo(text, "", [], taboos, confirmed_contents):
        hits.append("guard:violates_taboo")

    return len(hits) == 0, list(dict.fromkeys(hits))


def _filter_safe_items(
    items: Sequence[str],
    *,
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
) -> list[str]:
    safe: list[str] = []
    for item in items:
        ok_flag, _ = validate_script_zero_taboo(
            item, taboos=taboos, confirmed_contents=confirmed_contents
        )
        if ok_flag:
            safe.append(item)
    return safe


# ── 商品相关性 & 文本清洗辅助 ────────────────────────────────────────


def _score_product_relevance(
    product: Product,
    *,
    persona_tags: Sequence[str],
    fact_snippets: Sequence[str],
    context_hint: str | None = None,
) -> float:
    """轻量本地相关性评分，优先匹配客户人群标签、近期偏好与场景词。"""
    query_blob = " ".join(
        [" ".join(persona_tags), " ".join(fact_snippets), context_hint or ""]
    ).lower()
    prod_blob = " ".join(
        [
            product.name or "",
            product.category or "",
            product.selling_points or "",
            " ".join(product.scene_tags or []),
            product.target_audience or "",
        ]
    ).lower()

    score = 0.2 if product.status == "seasonal" else 0.1
    if not query_blob.strip():
        return round(score, 4)

    for tag in persona_tags:
        tl = tag.strip().lower()
        if tl and tl in prod_blob:
            score += 0.35

    q_bigrams = set(_BIGRAM_RE.findall(query_blob))
    if q_bigrams:
        overlap = sum(1 for bg in q_bigrams if bg in prod_blob)
        score += min(0.6, overlap / max(len(q_bigrams), 1) * 1.4)

    return round(min(score, 1.0), 4)


def _select_safe_product(
    products: Sequence[Product],
    *,
    guard: product_guard.PersonGuardContext,
    persona_tags: Sequence[str],
    safe_facts: Sequence[str],
    context_hint: str | None,
) -> tuple[dict[str, Any] | None, int]:
    scored = [
        (
            prod,
            _score_product_relevance(
                prod,
                persona_tags=persona_tags,
                fact_snippets=safe_facts,
                context_hint=context_hint,
            ),
        )
        for prod in products
    ]
    scored.sort(key=lambda pair: (-pair[1], pair[0].id or 0))
    passed, stats = product_guard.filter_products_by_guards(
        scored,
        taboos=guard.taboos,
        confirmed_contents=guard.confirmed_contents,
        budget_max=guard.budget_max,
        recent_ledger_notes=guard.recent_ledger_notes,
        dismissed_labels=guard.dismissed_labels,
        limit=5,
    )
    blocked_total = sum(stats.values())

    for item in passed:
        probe_text = (
            f"{item['name']} {item.get('category') or ''} {item.get('selling_points') or ''}"
        )
        is_safe, _ = validate_script_zero_taboo(
            probe_text,
            taboos=guard.taboos,
            confirmed_contents=guard.confirmed_contents,
        )
        if is_safe:
            return item, blocked_total
        blocked_total += 1
    return None, blocked_total


def _sanitize_single_line(raw: str | None, max_len: int = 240) -> str:
    """折叠换行与多余空白，防注入破坏 Prompt 结构。"""
    txt = re.sub(r"[\r\n\t]+", " ", (raw or "").strip())
    txt = re.sub(r"\s{2,}", " ", txt)
    return txt[:max_len]


def _clean_snippet(raw: str, max_len: int = 36) -> str:
    txt = _sanitize_single_line(raw, max_len=max_len + 16).strip("，。；;！!？?")
    if len(txt) > max_len:
        return txt[:max_len].rstrip("，、 ") + "…"
    return txt


def _build_salutation(nickname: str, persona_tags: Sequence[str]) -> str:
    clean_name = _sanitize_single_line(nickname, max_len=24)
    if clean_name:
        return clean_name
    if persona_tags:
        return "这边"
    return "您好"


# ── 安全兜底模板（离线 / 降级时使用） ────────────────────────────────


def _build_safe_direct_template(
    ctx: _DossierContext,
    *,
    context_hint: str | None,
) -> tuple[str, str, list[str]]:
    salutation = _build_salutation(ctx.nickname, ctx.safe_persona_tags)
    hint = _clean_snippet(context_hint or "", 36)
    taboos = ctx.guard.taboos
    confirmed = ctx.guard.confirmed_contents

    if hint:
        candidate = (
            f"{salutation}，关于「{hint}」的事跟您同步一下，"
            "这几天或下周初哪个时段方便，我提前把要点发您看。"
        )
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            return (
                candidate,
                "直接前置事由并给出清晰时间窗口，方便忙人快速回复",
                [f"本次目的：{hint}"],
            )

    if ctx.safe_event_titles:
        ev = _clean_snippet(ctx.safe_event_titles[0], 24)
        candidate = (
            f"{salutation}，看日程快到「{ev}」了，提前跟您确认下安排，"
            "有需要我提前配合的随时说。"
        )
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            return candidate, "围绕临近节点提前对齐安排，体现靠谱和主动性", [f"近期事件：{ev}"]

    if ctx.safe_facts:
        snippet = _clean_snippet(ctx.safe_facts[0], 28)
        candidate = (
            f"{salutation}，之前您提到「{snippet}」，这边刚好整理了点相关进展，"
            "方便的时候发您看一眼。"
        )
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            return candidate, "锚定对方此前关注点做简短进度同步", [f"近期记录：{snippet}"]

    return (
        f"{salutation}，手头有件事想跟您简短同步下，看您今明两天哪个空档方便，我整理成三句话发您。",
        "不打扰式预约时间，降低对方回复负担",
        [],
    )


def _build_safe_warm_template(
    ctx: _DossierContext,
    *,
    context_hint: str | None,
) -> tuple[str, str, list[str]]:
    salutation = _build_salutation(ctx.nickname, ctx.safe_persona_tags)
    hint = _clean_snippet(context_hint or "", 36)
    taboos = ctx.guard.taboos
    confirmed = ctx.guard.confirmed_contents

    if hint:
        candidate = (
            f"{salutation}，刚想到「{hint}」这件事，第一时间来跟您打个招呼，"
            "后续有新动静我再跟您同步。"
        )
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            return candidate, "紧扣本次具体事由自然开场", [f"本次目的：{hint}"]

    if ctx.safe_event_titles:
        ev = _clean_snippet(ctx.safe_event_titles[0], 24)
        candidate = f"{salutation}，临近「{ev}」了，提前跟您道个喜，祝这段时间一切推进顺利。"
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            return candidate, "借临近重要节点自然建立联系，不突兀", [f"近期事件：{ev}"]

    if ctx.safe_facts:
        snippet = _clean_snippet(ctx.safe_facts[0], 28)
        candidate = (
            f"{salutation}，刚看到个资料一下想起您之前提过的「{snippet}」，"
            "不知这件事最近进展怎么样了？"
        )
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            return candidate, "回扣对方提过的具体近况，引发自然回复", [f"近期记录：{snippet}"]

    return (
        f"{salutation}，最近行业里刚看到份挺实在的资料，"
        "想起您之前关注过这类方向，晚点整理好摘录发您参考。",
        "用轻价值信息代替无效寒暄，自然重启对话",
        [],
    )


def _build_safe_recommend_template(
    ctx: _DossierContext,
    *,
    product: dict[str, Any] | None,
) -> tuple[str, str, list[str], dict[str, Any] | None]:
    salutation = _build_salutation(ctx.nickname, ctx.safe_persona_tags)
    taboos = ctx.guard.taboos
    confirmed = ctx.guard.confirmed_contents
    evidence_used: list[str] = []

    if product is not None:
        prod_name = _clean_snippet(str(product.get("name") or ""), 30)
        selling = _clean_snippet(str(product.get("selling_points") or ""), 32)
        price_label = product.get("price_label")

        hook = ""
        if ctx.safe_facts:
            snippet = _clean_snippet(ctx.safe_facts[0], 24)
            hook = f"记得您之前提过「{snippet}」，"
            evidence_used.append(f"近期记录：{snippet}")
        elif ctx.safe_persona_tags:
            tag = _clean_snippet(ctx.safe_persona_tags[0], 14)
            hook = "想着挺合您平时的口味，"
            evidence_used.append(f"身份标签：{tag}")

        detail_part = f"（{selling}）" if selling else ""
        price_part = f"，参考价 {price_label}" if price_label else ""
        candidate = (
            f"{salutation}，{hook}手头刚好有一批「{prod_name}」{detail_part}{price_part}，"
            "品质很稳，发您瞄一眼，有需要随时留一份给您。"
        )
        if validate_script_zero_taboo(candidate, taboos=taboos, confirmed_contents=confirmed)[0]:
            evidence_used.append(f"合规品：{prod_name}")
            return candidate, "结合对方偏好自然带出合规好物，不施压", evidence_used, product

        minimal = (
            f"{salutation}，手头刚好留了点「{prod_name}」，"
            "觉得可能合您心意，发您看看，有需要跟我说一声。"
        )
        if validate_script_zero_taboo(minimal, taboos=taboos, confirmed_contents=confirmed)[0]:
            return minimal, "克制分享合规品名，避免卖点踩雷", [f"合规品：{prod_name}"], product

    fallback = (
        f"{salutation}，近期如果您这边有商务伴手礼或自用选品需要，"
        "随时跟我说下预算和对象，我按您的标准先帮您筛两三个稳妥选项。"
    )
    return fallback, "无匹配在售品时改为顾问式选礼服务切入，绝不编造品名", [], None


# ── 上下文加载 & Prompt 拼装 ─────────────────────────────────────────


def _format_role_and_stage(rel: Relationship | None) -> str:
    if rel is None:
        return "未知角色 · 普通联系人"
    roles = [_ROLE_LABELS.get(r, r) for r in (rel.roles or []) if str(r).strip()]
    role_str = " / ".join(roles) if roles else "联系人"
    stage_str = _STAGE_LABELS.get(rel.stage or "", rel.stage or "熟悉")
    circle_str = "核心圈" if rel.circle == "core" else "泛客池"
    return f"{role_str} · {stage_str} · {circle_str}"


def _format_temp_and_gap(rel: Relationship | None, snap: TemperatureSnapshot | None) -> str:
    parts: list[str] = []
    if rel and rel.last_interaction_at:
        last_dt = rel.last_interaction_at
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=UTC)
        days = max(0, (datetime.now(UTC) - last_dt).days)
        parts.append("今天刚联系" if days == 0 else f"距上次联系 {days} 天")
    else:
        parts.append("暂无明确联系时间记录")

    score = snap.score if snap and snap.score is not None else (rel.temp_score if rel else None)
    trend = snap.trend if snap and snap.trend is not None else None
    if score is not None:
        trend_str = ""
        if trend is not None and trend != 0:
            trend_str = f"（较前期 {'+' if trend > 0 else ''}{trend}）"
        parts.append(f"关系温度 {score}/100{trend_str}")
    return "；".join(parts)


async def _load_dossier_context(session: AsyncSession, person_id: int) -> _DossierContext:
    """一次性加载并清洗整人档案上下文（复用 guard.relationship，零重复查询）。"""
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    guard = await product_guard.load_person_guard_context(session, person_id)
    rel = guard.relationship
    raw_tags = [str(t).strip() for t in (person.persona_tags or []) if str(t).strip()]
    safe_tags = _filter_safe_items(
        raw_tags, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
    )

    latest_temp = (
        await session.execute(
            select(TemperatureSnapshot)
            .where(TemperatureSnapshot.person_id == person_id)
            .order_by(TemperatureSnapshot.day.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    episodic_rows = list(
        (
            await session.execute(
                select(EpisodicMemory)
                .where(EpisodicMemory.person_id == person_id)
                .order_by(EpisodicMemory.period_end.desc())
                .limit(2)
            )
        )
        .scalars()
        .all()
    )
    ep_candidates = [
        f"{ep.period_start}~{ep.period_end}: {txt}"
        for ep in episodic_rows
        if (txt := _clean_snippet(ep.summary, 140))
    ]
    episodic_summaries = _filter_safe_items(
        ep_candidates, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
    )

    recent_facts = list(
        (
            await session.execute(
                select(Fact)
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.category != "taboo",
                    Fact.superseded_by.is_(None),
                )
                .order_by(Fact.last_confirmed_at.desc().nulls_last(), Fact.created_at.desc())
                .limit(14)
            )
        )
        .scalars()
        .all()
    )
    safe_facts = _filter_safe_items(
        [(f.content or "").strip() for f in recent_facts if (f.content or "").strip()],
        taboos=guard.taboos,
        confirmed_contents=guard.confirmed_contents,
    )

    today_date = local_today()
    recent_events = list(
        (
            await session.execute(
                select(Event)
                .where(Event.person_id == person_id, Event.status == "confirmed")
                .order_by(Event.occurs_on.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    safe_events: list[str] = []
    safe_event_titles: list[str] = []
    for ev in recent_events:
        title = (ev.title or "").strip()
        if not title:
            continue
        if not validate_script_zero_taboo(
            title, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
        )[0]:
            continue
        delta_days = (ev.occurs_on - today_date).days
        if delta_days == 0:
            when = "今天"
        elif delta_days > 0:
            when = f"{delta_days}天后({ev.occurs_on.isoformat()})"
        else:
            when = f"{-delta_days}天前({ev.occurs_on.isoformat()})"
        safe_events.append(f"{title}（{when}）")
        safe_event_titles.append(title)

    ledger_rows = list(
        (
            await session.execute(
                select(Ledger)
                .where(
                    Ledger.person_id == person_id,
                    Ledger.status == "confirmed",
                    Ledger.deleted_at.is_(None),
                )
                .order_by(Ledger.occurred_at.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    ledger_candidates: list[str] = []
    for row in ledger_rows:
        direction_zh = "对方给我" if row.direction == "in" else "我给对方"
        kind_zh = _LEDGER_KIND_LABELS.get(row.kind, row.kind)
        note_part = f"（{_clean_snippet(row.note, 32)}）" if row.note else ""
        ledger_candidates.append(
            f"{row.occurred_at.isoformat()} {direction_zh}{kind_zh}{note_part}"
        )
    recent_ledgers = _filter_safe_items(
        ledger_candidates, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
    )

    safe_summary: str | None = None
    if person.summary and validate_script_zero_taboo(
        person.summary, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
    )[0]:
        safe_summary = person.summary

    return _DossierContext(
        person_id=person_id,
        nickname=person.nickname,
        guard=guard,
        raw_persona_tags=raw_tags,
        safe_persona_tags=safe_tags,
        role_and_stage=_format_role_and_stage(rel),
        temp_and_gap=_format_temp_and_gap(rel, latest_temp),
        safe_summary=safe_summary,
        episodic_summaries=episodic_summaries,
        safe_facts=safe_facts,
        safe_events=safe_events,
        safe_event_titles=safe_event_titles,
        recent_ledgers=recent_ledgers,
    )


def _build_prompt(
    ctx: _DossierContext,
    *,
    safe_product: dict[str, Any] | None,
    scene: FollowupScene | None,
    context_hint: str | None,
) -> str:
    """使用单趟正则替换拼装 v2_followup Prompt（彻底杜绝二次占位符展开）。"""
    prod_desc = (
        f"合规候选商品/礼品：{safe_product['name']}（品类：{safe_product['category']}，"
        f"参考价：{safe_product.get('price_label') or '未标价'}，"
        f"卖点：{safe_product.get('selling_points') or '无'}）"
        if safe_product
        else (
            "无合规可推商品：recommend 风格严禁编造任何商品名，"
            "请改为提供具体实用价值或选礼协助的自然切入。"
        )
    )
    facts_block = (
        "\n".join(f"  - {_sanitize_single_line(f, 120)}" for f in ctx.safe_facts[:10])
        if ctx.safe_facts
        else "  - 暂无"
    )
    hint_clean = _sanitize_single_line(context_hint, 240)
    replacements = {
        "{nickname}": _sanitize_single_line(ctx.nickname, 40) or "对方",
        "{role_and_stage}": ctx.role_and_stage,
        "{temp_and_gap}": ctx.temp_and_gap,
        "{persona_tags}": "、".join(ctx.safe_persona_tags) if ctx.safe_persona_tags else "暂无",
        "{summary}": _clean_snippet(ctx.safe_summary or "", 260) or "暂无整人综述",
        "{episodic_summaries}": (
            "；".join(ctx.episodic_summaries[:2]) if ctx.episodic_summaries else "暂无近期情景摘要"
        ),
        "{safe_facts}": facts_block,
        "{safe_events}": "；".join(ctx.safe_events[:5]) if ctx.safe_events else "暂无",
        "{recent_ledgers}": "；".join(ctx.recent_ledgers[:5]) if ctx.recent_ledgers else "暂无",
        "{taboos}": "、".join(ctx.guard.taboos) if ctx.guard.taboos else "无",
        "{scene_label}": _SCENE_LABELS.get(scene or "", "常规关系维护（自动结合档案判断最佳切口）"),
        "{context_hint}": hint_clean or "无额外指定，请基于档案里最有价值的近况或关系节点切入",
        "{prod_desc}": prod_desc,
    }
    return _PLACEHOLDER_RE.sub(lambda m: replacements[m.group(0)], _load_prompt_template())


# ── LLM 调用与单风格终审护栏 ─────────────────────────────────────────


def _normalize_llm_entry(raw: Any) -> dict[str, Any] | None:
    """兼容新版结构化对象 `{text, strategy, evidence_used}` 与旧版纯字符串。"""
    if isinstance(raw, str):
        cleaned = raw.strip()
        return {"text": cleaned, "strategy": "", "evidence_used": []} if cleaned else None
    if isinstance(raw, dict):
        text_val = str(raw.get("text") or "").strip()
        if not text_val:
            return None
        strategy = str(raw.get("strategy") or "").strip()[:100]
        raw_ev = raw.get("evidence_used")
        ev_list: list[str] = []
        if isinstance(raw_ev, list):
            for item in raw_ev[:4]:
                s = str(item or "").strip()
                if s:
                    ev_list.append(s[:80])
        return {"text": text_val, "strategy": strategy, "evidence_used": ev_list}
    return None


def _classify_llm_error(exc: Exception) -> FallbackReason:
    if isinstance(exc, AppError) and exc.code == ErrorCode.AI_TIMEOUT:
        return "timeout"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "upstream_error"


async def _try_llm_generate(
    *,
    ctx: _DossierContext,
    safe_product: dict[str, Any] | None,
    scene: FollowupScene | None,
    context_hint: str | None,
) -> tuple[dict[str, dict[str, Any]] | None, FallbackReason | None]:
    """调用主备 LLM（`vision.vision.extract`，关闭 CoT 思考防空包）生成三风格话术。"""
    if not vision._providers():
        return None, "no_provider"

    prompt = _build_prompt(
        ctx, safe_product=safe_product, scene=scene, context_hint=context_hint
    )
    try:
        reply = await vision.vision.extract(
            prompt=prompt,
            schema={"type": "object"},
            temperature=0.6,
            thinking=False,
        )
        parsed = reply.parsed if isinstance(reply.parsed, dict) else {}
        entries: dict[str, dict[str, Any]] = {}
        for key in ("direct", "warm", "recommend"):
            normalized = _normalize_llm_entry(parsed.get(key))
            if normalized:
                entries[key] = normalized
        if entries:
            return entries, None
        return None, "empty_output"
    except Exception as exc:  # noqa: BLE001 — 上游波动优雅降级并返回稳定枚举原因
        reason = _classify_llm_error(exc)
        logger.warning(
            "followup_script_llm_fallback reason=%s error=%s", reason, type(exc).__name__
        )
        return None, reason


def _resolve_and_guard_variant(
    *,
    person_id: int,
    style: FollowupStyle,
    llm_entry: dict[str, Any] | None,
    llm_reason: FallbackReason | None,
    fallback_text: str,
    fallback_strategy: str,
    fallback_ev: list[str],
    safe_product: dict[str, Any] | None,
    fallback_product: dict[str, Any] | None,
    guard: product_guard.PersonGuardContext,
) -> _ResolvedVariant:
    """统一执行 LLM 校验 → 模板降级 → 依据清洗 → 最终零禁忌双保险。"""
    taboos = guard.taboos
    confirmed = guard.confirmed_contents

    text = fallback_text
    strategy = fallback_strategy
    evidence = _filter_safe_items(fallback_ev, taboos=taboos, confirmed_contents=confirmed)
    source: Literal["llm", "template"] = "template"
    reason: FallbackReason | None = llm_reason or "missing_variant"
    product = fallback_product if style == "recommend" else None

    if llm_entry and llm_entry.get("text"):
        if validate_script_zero_taboo(
            llm_entry["text"], taboos=taboos, confirmed_contents=confirmed
        )[0]:
            text = llm_entry["text"]
            strat_candidate = llm_entry.get("strategy") or ""
            strategy = (
                strat_candidate
                if strat_candidate
                and validate_script_zero_taboo(
                    strat_candidate, taboos=taboos, confirmed_contents=confirmed
                )[0]
                else ""
            )
            evidence = _filter_safe_items(
                llm_entry.get("evidence_used") or [], taboos=taboos, confirmed_contents=confirmed
            )
            source = "llm"
            reason = None
            product = safe_product if style == "recommend" else None
        else:
            reason = "taboo_blocked"
            logger.warning(
                "followup_script_taboo_blocked person_id=%s style=%s source=llm",
                person_id,
                style,
            )

    # 终审双保险：若连兜底模板（如含敏感称呼）也命中禁忌，强制清空依据与商品
    if not validate_script_zero_taboo(text, taboos=taboos, confirmed_contents=confirmed)[0]:
        logger.warning(
            "followup_script_taboo_blocked person_id=%s style=%s source=final_guard",
            person_id,
            style,
        )
        text, strategy = _FINAL_GUARD_COPY[style]
        evidence = []
        source = "template"
        reason = "taboo_blocked"
        product = None

    return _ResolvedVariant(
        style=style,
        text=text,
        strategy=strategy,
        evidence_used=evidence,
        source=source,
        fallback_reason=reason,
        recommended_product=product,
    )


def _format_product_out(product: dict[str, Any] | None) -> dict[str, Any] | None:
    if product is None:
        return None
    return {
        "id": product["id"],
        "name": product["name"],
        "category": product["category"],
        "price_label": product.get("price_label"),
        "selling_points": product.get("selling_points") or "",
    }


def _variant_to_dict(v: _ResolvedVariant) -> dict[str, Any]:
    return {
        "style": v.style,
        "label": _STYLE_LABELS[v.style],
        "text": v.text,
        "strategy": v.strategy,
        "evidence_used": v.evidence_used,
        "recommended_product": _format_product_out(v.recommended_product),
        "taboo_checked": True,
        "source": v.source,
        "fallback_reason": v.fallback_reason,
    }


# ── 对外主服务入口 ───────────────────────────────────────────────────


async def generate_followup_scripts(
    session: AsyncSession,
    person_id: int,
    *,
    style: RequestedStyle = "all",
    scene: FollowupScene | None = None,
    context_hint: str | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """生成多风格（克制直接 / 借事升温 / 带礼推品）跟进话术，强制执行 M4 0-禁忌穿透校验。"""
    ctx = await _load_dossier_context(session, person_id)

    products = list(
        (
            await session.execute(
                select(Product)
                .where(Product.status.in_(("active", "seasonal")))
                .order_by(Product.updated_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    safe_product, blocked_products_count = _select_safe_product(
        products,
        guard=ctx.guard,
        persona_tags=ctx.safe_persona_tags,
        safe_facts=ctx.safe_facts,
        context_hint=context_hint,
    )

    llm_drafts: dict[str, dict[str, Any]] | None = None
    llm_reason: FallbackReason | None = None if use_llm else "disabled"
    if use_llm:
        raw_llm = await _try_llm_generate(
            ctx=ctx, safe_product=safe_product, scene=scene, context_hint=context_hint
        )
        # 兼容历史单测直接 monkeypatch `_try_llm_generate` 返回旧 dict[str, str]
        if isinstance(raw_llm, tuple):
            llm_drafts, llm_reason = raw_llm
        elif isinstance(raw_llm, dict):
            llm_drafts = {
                k: norm
                for k, v in raw_llm.items()
                if (norm := _normalize_llm_entry(v)) is not None
            }
            llm_reason = None if llm_drafts else "empty_output"

    tpl_direct, direct_strat, direct_ev = _build_safe_direct_template(
        ctx, context_hint=context_hint
    )
    tpl_warm, warm_strat, warm_ev = _build_safe_warm_template(ctx, context_hint=context_hint)
    tpl_rec, rec_strat, rec_ev, tpl_product = _build_safe_recommend_template(
        ctx, product=safe_product
    )

    direct_v = _resolve_and_guard_variant(
        person_id=person_id,
        style="direct",
        llm_entry=(llm_drafts or {}).get("direct"),
        llm_reason=llm_reason,
        fallback_text=tpl_direct,
        fallback_strategy=direct_strat,
        fallback_ev=direct_ev,
        safe_product=None,
        fallback_product=None,
        guard=ctx.guard,
    )
    warm_v = _resolve_and_guard_variant(
        person_id=person_id,
        style="warm",
        llm_entry=(llm_drafts or {}).get("warm"),
        llm_reason=llm_reason,
        fallback_text=tpl_warm,
        fallback_strategy=warm_strat,
        fallback_ev=warm_ev,
        safe_product=None,
        fallback_product=None,
        guard=ctx.guard,
    )
    rec_v = _resolve_and_guard_variant(
        person_id=person_id,
        style="recommend",
        llm_entry=(llm_drafts or {}).get("recommend"),
        llm_reason=llm_reason,
        fallback_text=tpl_rec,
        fallback_strategy=rec_strat,
        fallback_ev=rec_ev,
        safe_product=safe_product,
        fallback_product=tpl_product,
        guard=ctx.guard,
    )

    # 兼容旧调用方传 style="both" 仍默认 active_style="warm"；新版 style="all" 默认 "direct"
    if style in ("direct", "warm", "recommend"):
        active_style: FollowupStyle = style
    elif style == "both":
        active_style = "warm"
    else:
        active_style = "direct"

    variants = (direct_v, warm_v, rec_v)
    top_fallback_reason: FallbackReason | None = None
    if all(v.source == "template" for v in variants):
        top_fallback_reason = llm_reason or next(
            (v.fallback_reason for v in variants if v.fallback_reason), "empty_output"
        )
    elif any(v.fallback_reason == "taboo_blocked" for v in variants):
        top_fallback_reason = "taboo_blocked"

    logger.info(
        "followup_script_generated person_id=%s style=%s scene=%s "
        "direct=%s warm=%s rec=%s prod=%s blocked=%s",
        person_id,
        active_style,
        scene or "auto",
        direct_v.source,
        warm_v.source,
        rec_v.source,
        rec_v.recommended_product is not None,
        blocked_products_count,
    )
    return {
        "person_id": person_id,
        "nickname": ctx.nickname,
        "active_style": active_style,
        "scene": scene,
        "prompt_version": PROMPT_VERSION,
        "llm_fallback_reason": top_fallback_reason,
        "persona_tags": ctx.raw_persona_tags,
        "taboos_guarded": list(ctx.guard.taboos),
        "blocked_products_count": blocked_products_count,
        "scripts": {
            "direct": _variant_to_dict(direct_v),
            "warm": _variant_to_dict(warm_v),
            "recommend": _variant_to_dict(rec_v),
        },
        "generated_at": datetime.now(UTC).isoformat(),
    }


async def record_followup_adoption(
    session: AsyncSession,
    *,
    user_id: int,
    person_id: int,
    style: FollowupStyle,
    action: AdoptAction = "adopt",
    product_id: int | None = None,
    edited: bool = False,
) -> dict[str, Any]:
    """记录多风格跟进话术的采纳/复制/重拟反馈（零隐私写入 `telemetry_daily_rollups`）。"""
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    today = local_today()
    model_key = f"followup:{style}"
    accepted_delta = 1 if action in ("adopt", "copy") and not edited else 0
    edited_delta = 1 if edited else 0

    product_delta = 1 if product_id is not None else 0
    initial_extra = {"actions": {action: 1}, "with_product_count": product_delta}

    existing_extra = func.coalesce(
        TelemetryDailyRollup.extra_metrics,
        cast(literal("{}"), JSONB),
    )
    existing_actions = func.coalesce(
        existing_extra.op("->")("actions"),
        cast(literal("{}"), JSONB),
    )
    prev_action_count = func.coalesce(
        cast(existing_actions.op("->>")(action), Integer),
        0,
    )
    next_actions = func.jsonb_set(
        existing_actions,
        cast(array([action]), ARRAY(Text)),
        func.to_jsonb(prev_action_count + 1),
        True,
    )
    prev_product_count = func.coalesce(
        cast(existing_extra.op("->>")("with_product_count"), Integer),
        0,
    )
    merged_extra = func.jsonb_set(
        func.jsonb_set(
            existing_extra,
            cast(array(["actions"]), ARRAY(Text)),
            next_actions,
            True,
        ),
        cast(array(["with_product_count"]), ARRAY(Text)),
        func.to_jsonb(prev_product_count + product_delta),
        True,
    )

    stmt = pg_insert(TelemetryDailyRollup).values(
        user_id=user_id,
        rollup_date=today,
        channel="recommend",
        prompt_version=PROMPT_VERSION,
        model=model_key,
        run_count=1,
        ok_count=1,
        degraded_count=0,
        failed_count=0,
        accepted_count=accepted_delta,
        edited_count=edited_delta,
        rejected_count=0,
        revoked_count=0,
        extra_metrics=initial_extra,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "rollup_date", "channel", "prompt_version", "model"],
        set_={
            "run_count": TelemetryDailyRollup.run_count + 1,
            "ok_count": TelemetryDailyRollup.ok_count + 1,
            "accepted_count": TelemetryDailyRollup.accepted_count + accepted_delta,
            "edited_count": TelemetryDailyRollup.edited_count + edited_delta,
            "extra_metrics": merged_extra,
            "updated_at": func.now(),
        },
    )
    await session.execute(stmt)

    await session.commit()
    logger.info(
        "followup_script_adopted person_id=%s style=%s action=%s edited=%s has_product=%s",
        person_id,
        style,
        action,
        edited,
        product_id is not None,
    )
    return {
        "recorded": True,
        "person_id": person_id,
        "style": style,
        "action": action,
        "edited": edited,
        "product_id": product_id,
        "recorded_at": datetime.now(UTC).isoformat(),
    }
