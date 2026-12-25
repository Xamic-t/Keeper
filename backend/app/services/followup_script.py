"""双风格跟进话术生成与采纳反馈服务（v1.1.6）。

支持两种克制、自然的私域跟进风格：
  - `warm`（温和寒暄）：结合人群标签、近况/偏好事实与近期事件自然问候，不推销；
  - `recommend`（自然推品）：结合人群标签、近况与合规在售商品带出 1 件推荐，无合规品时温和询需。

硬红线（M4 严格 0 禁忌穿透）：
  1. 商品筛选复用 `product_guard.filter_products_by_guards`（状态/禁忌/预算/防重）；
  2. 生成的最终话术必须通过 `validate_script_zero_taboo` 后置强校验，
     一旦命中任意显性禁忌词、单字词干或隐性冲突标记，立即回退至零禁忌安全模板并复检；
  3. 不 import fastapi，查询走 RLS 不写 `where user_id`，日志零 PII（仅记 person_id/枚举）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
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
from app.models.person import Person
from app.models.product import Product
from app.services import product_guard, vision

logger = logging.getLogger(__name__)

FollowupStyle = Literal["warm", "recommend"]
RequestedStyle = Literal["warm", "recommend", "both"]
AdoptAction = Literal["copy", "adopt", "regenerate"]

PROMPT_VERSION = "followup_v1"

_STYLE_LABELS: dict[str, str] = {
    "warm": "温和寒暄",
    "recommend": "自然推品",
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
    """M4 后置严格 0 禁忌穿透校验。

    不剥离「无XX/0蔗糖」安全否定词——对外跟进话术中即便以否定方式提及客户雷区词也一律拦截。
    返回 `(is_safe, matched_reasons)`（reasons 仅用于内部决策，不写日志）。
    """
    raw_low = (text or "").strip().lower()
    if not raw_low:
        return False, ["empty_script"]

    hits: list[str] = []
    # 1) 显性禁忌词与单字强禁忌词干直接字面碰撞（不做安全否定剥离）
    for term in _extract_strict_taboo_terms(taboos):
        t_low = term.lower()
        if t_low and t_low in raw_low:
            hits.append(f"explicit:{t_low}")

    # 2) 隐性禁忌硬规则直接字面碰撞（同样不做安全否定剥离）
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

    # 3) 叠加 product_guard 通用校验兜底
    if not hits and product_guard.violates_taboo(
        text,
        "",
        [],
        taboos,
        confirmed_contents,
    ):
        hits.append("guard:violates_taboo")

    return len(hits) == 0, list(dict.fromkeys(hits))


def _score_product_relevance(
    product: Product,
    *,
    persona_tags: Sequence[str],
    fact_snippets: Sequence[str],
    context_hint: str | None = None,
) -> float:
    """轻量本地相关性评分，优先匹配客户人群标签、近期偏好与场景词。"""
    query_blob = " ".join(
        [
            " ".join(persona_tags),
            " ".join(fact_snippets),
            context_hint or "",
        ]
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


def _clean_snippet(raw: str, max_len: int = 36) -> str:
    txt = re.sub(r"\s+", " ", (raw or "").strip()).strip("，。；;！!？?")
    if len(txt) > max_len:
        return txt[:max_len].rstrip("，、 ") + "…"
    return txt


def _build_salutation(nickname: str, persona_tags: Sequence[str]) -> str:
    clean_name = (nickname or "").strip()[:24]
    if clean_name:
        return clean_name
    if persona_tags:
        return "这边"
    return "最近"


def _build_safe_warm_template(
    *,
    nickname: str,
    persona_tags: Sequence[str],
    safe_facts: Sequence[str],
    safe_events: Sequence[str],
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
) -> tuple[str, list[str]]:
    """构建严格零禁忌的温和寒暄模板。"""
    salutation = _build_salutation(nickname, persona_tags)
    evidence_used: list[str] = []

    if safe_events:
        ev = _clean_snippet(safe_events[0], 24)
        candidate = f"{salutation}，快到「{ev}」了，提前跟您打个招呼。最近忙不忙？有空随时聊两句。"
        ok_flag, _ = validate_script_zero_taboo(
            candidate, taboos=taboos, confirmed_contents=confirmed_contents
        )
        if ok_flag:
            evidence_used.append(f"近期事件：{ev}")
            return candidate, evidence_used

    if safe_facts:
        snippet = _clean_snippet(safe_facts[0], 28)
        candidate = (
            f"{salutation}，最近想起您之前提过「{snippet}」，"
            "顺手问候一声，近来一切都顺心吧？"
        )
        ok_flag, _ = validate_script_zero_taboo(
            candidate, taboos=taboos, confirmed_contents=confirmed_contents
        )
        if ok_flag:
            evidence_used.append(f"近期记录：{snippet}")
            return candidate, evidence_used

    if persona_tags:
        tag = _clean_snippet(persona_tags[0], 14)
        candidate = f"{salutation}，这两天整理手头事务，想起您平时忙，顺手问候一下近况，注意休息。"
        ok_flag, _ = validate_script_zero_taboo(
            candidate, taboos=taboos, confirmed_contents=confirmed_contents
        )
        if ok_flag:
            evidence_used.append(f"身份标签：{tag}")
            return candidate, evidence_used

    return f"{salutation}，好久没跟您聊几句了，最近忙不忙？顺手问候一声，祝近来一切顺心。", []


def _build_safe_recommend_template(
    *,
    nickname: str,
    persona_tags: Sequence[str],
    safe_facts: Sequence[str],
    product: dict[str, Any] | None,
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
) -> tuple[str, list[str], dict[str, Any] | None]:
    """构建严格零禁忌的自然推品模板（无合规商品时温和过渡，绝不编造）。"""
    salutation = _build_salutation(nickname, persona_tags)
    evidence_used: list[str] = []

    if product is not None:
        prod_name = _clean_snippet(str(product.get("name") or ""), 30)
        selling = _clean_snippet(str(product.get("selling_points") or ""), 36)
        price_label = product.get("price_label")

        hook = ""
        if safe_facts:
            snippet = _clean_snippet(safe_facts[0], 24)
            hook = f"记得您之前提过「{snippet}」，"
            evidence_used.append(f"近期记录：{snippet}")
        elif persona_tags:
            tag = _clean_snippet(persona_tags[0], 14)
            hook = "结合您平时的偏好，"
            evidence_used.append(f"身份标签：{tag}")

        detail_part = f"（{selling}）" if selling else ""
        price_part = f"，大概 {price_label}" if price_label else ""
        candidate = (
            f"{salutation}，{hook}最近店里新到一款「{prod_name}」{detail_part}{price_part}，"
            "看着挺契合的，顺手发您参考一下；有需要随时跟我说，不急。"
        )
        ok_flag, _ = validate_script_zero_taboo(
            candidate, taboos=taboos, confirmed_contents=confirmed_contents
        )
        if ok_flag:
            evidence_used.append(f"在售商品：{prod_name}")
            return candidate, evidence_used, product

        # 商品卖点偶发触发禁忌词时，尝试仅保留品名；仍不安全则彻底退回无商品安全询需
        minimal = (
            f"{salutation}，最近上新了「{prod_name}」，"
            "觉得可能合您心意，顺手发您看看，有需要再跟我说。"
        )
        ok_min, _ = validate_script_zero_taboo(
            minimal, taboos=taboos, confirmed_contents=confirmed_contents
        )
        if ok_min:
            return minimal, [f"在售商品：{prod_name}"], product

    fallback = (
        f"{salutation}，最近这边陆续整理了一些新品，如果您近期有自用或送礼打算，"
        "随时跟我说一声，我按您平时的习惯帮您先挑几款合适的。"
    )
    return fallback, [], None


async def _try_llm_generate(
    *,
    nickname: str,
    persona_tags: Sequence[str],
    safe_facts: Sequence[str],
    safe_events: Sequence[str],
    safe_product: dict[str, Any] | None,
    taboos: Sequence[str],
    context_hint: str | None,
) -> dict[str, str] | None:
    """尝试调用主备 LLM 生成双风格话术；未配置 Key 或异常时静默返回 None。"""
    if not vision._providers():
        return None

    prod_desc = (
        f"推荐候选在售商品：{safe_product['name']}（品类：{safe_product['category']}，"
        f"参考价：{safe_product.get('price_label') or '未标价'}，"
        f"卖点：{safe_product.get('selling_points') or '无'}）"
        if safe_product
        else "当前无合规可推商品：recommend 风格只能温和询问近期需求，严禁编造任何商品名。"
    )
    prompt = (
        "你是私域关系维护助手，请为以下联系人生成两条简短、克制、有温度但不油腻的微信跟进话术，"
        "严格输出 JSON：{\"warm\": \"...\", \"recommend\": \"...\"}。\n"
        "硬规则：\n"
        "1. 每条 40-110 字，口语自然，无营销感、无浮夸感叹号；\n"
        "2. warm（温和寒暄）：纯关心与近况衔接，绝不提商品或推销；\n"
        "3. recommend（自然推品）：自然顺手提及给定的合规商品，不强推；\n"
        "4. 禁忌零穿透：绝对不要出现客户任何禁忌词或其隐性冲突品类"
        "（哪怕说「不含XX」也绝对禁止）。\n"
        f"联系人称呼：{nickname}\n"
        f"身份/人群标签：{', '.join(persona_tags) if persona_tags else '无'}\n"
        f"近期已确认事实：{'；'.join(safe_facts[:4]) if safe_facts else '无'}\n"
        f"近期事件：{'；'.join(safe_events[:3]) if safe_events else '无'}\n"
        f"补充场景提示：{context_hint or '无'}\n"
        f"客户禁忌（严格禁止提及或触碰）：{'、'.join(taboos) if taboos else '无'}\n"
        f"{prod_desc}"
    )
    try:
        reply = await vision.client.extract(
            prompt=prompt,
            schema={
                "type": "object",
                "properties": {"warm": {"type": "string"}, "recommend": {"type": "string"}},
            },
        )
        parsed = reply.parsed if isinstance(reply.parsed, dict) else {}
        warm = str(parsed.get("warm") or "").strip()
        rec = str(parsed.get("recommend") or "").strip()
        if warm or rec:
            return {"warm": warm, "recommend": rec}
    except Exception as exc:  # noqa: BLE001 — 上游波动静默回退至安全模板
        logger.warning("followup_script_llm_fallback error=%s", type(exc).__name__)
    return None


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

    # 对通过 M4 的候选商品再做一次零禁忌字面复检
    for item in passed:
        probe_text = f"{item['name']} {item.get('selling_points') or ''}"
        is_safe, _ = validate_script_zero_taboo(
            probe_text,
            taboos=guard.taboos,
            confirmed_contents=guard.confirmed_contents,
        )
        if is_safe:
            return item, blocked_total
        blocked_total += 1
    return None, blocked_total


async def generate_followup_scripts(
    session: AsyncSession,
    person_id: int,
    *,
    style: RequestedStyle = "both",
    context_hint: str | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """生成双风格（温和寒暄 + 自然推品）跟进话术，强制执行 M4 0-禁忌穿透校验。"""
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    guard = await product_guard.load_person_guard_context(session, person_id)
    persona_tags = [str(t).strip() for t in (person.persona_tags or []) if str(t).strip()]

    # 加载最近已确认的非禁忌事实（按时间倒序）
    recent_facts = list(
        (
            await session.execute(
                select(Fact)
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.category != "taboo",
                )
                .order_by(Fact.last_confirmed_at.desc().nulls_last(), Fact.created_at.desc())
                .limit(12)
            )
        )
        .scalars()
        .all()
    )
    safe_facts: list[str] = []
    for f in recent_facts:
        txt = (f.content or "").strip()
        if not txt:
            continue
        ok_fact, _ = validate_script_zero_taboo(
            txt, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
        )
        if ok_fact:
            safe_facts.append(txt)

    # 加载近期已确认事件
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
    for ev in recent_events:
        title = (ev.title or "").strip()
        if not title:
            continue
        ok_ev, _ = validate_script_zero_taboo(
            title, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
        )
        if ok_ev:
            safe_events.append(title)

    # 查询在售 / 季节限定自有商品并过 M4 四道硬拦截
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
        guard=guard,
        persona_tags=persona_tags,
        safe_facts=safe_facts,
        context_hint=context_hint,
    )

    llm_drafts: dict[str, str] | None = None
    if use_llm:
        llm_drafts = await _try_llm_generate(
            nickname=person.nickname,
            persona_tags=persona_tags,
            safe_facts=safe_facts,
            safe_events=safe_events,
            safe_product=safe_product,
            taboos=guard.taboos,
            context_hint=context_hint,
        )

    # 1) 温和寒暄（warm）
    tpl_warm, warm_evidence = _build_safe_warm_template(
        nickname=person.nickname,
        persona_tags=persona_tags,
        safe_facts=safe_facts,
        safe_events=safe_events,
        taboos=guard.taboos,
        confirmed_contents=guard.confirmed_contents,
    )
    warm_text = tpl_warm
    warm_source: Literal["llm", "template"] = "template"
    if llm_drafts and llm_drafts.get("warm"):
        ok_llm, _ = validate_script_zero_taboo(
            llm_drafts["warm"],
            taboos=guard.taboos,
            confirmed_contents=guard.confirmed_contents,
        )
        if ok_llm:
            warm_text = llm_drafts["warm"]
            warm_source = "llm"
        else:
            logger.warning(
                "followup_script_taboo_blocked person_id=%s style=warm source=llm",
                person_id,
            )

    # 2) 自然推品（recommend）
    tpl_rec, rec_evidence, final_product = _build_safe_recommend_template(
        nickname=person.nickname,
        persona_tags=persona_tags,
        safe_facts=safe_facts,
        product=safe_product,
        taboos=guard.taboos,
        confirmed_contents=guard.confirmed_contents,
    )
    rec_text = tpl_rec
    rec_source: Literal["llm", "template"] = "template"
    if llm_drafts and llm_drafts.get("recommend"):
        ok_llm, _ = validate_script_zero_taboo(
            llm_drafts["recommend"],
            taboos=guard.taboos,
            confirmed_contents=guard.confirmed_contents,
        )
        if ok_llm:
            rec_text = llm_drafts["recommend"]
            rec_source = "llm"
        else:
            logger.warning(
                "followup_script_taboo_blocked person_id=%s style=recommend source=llm",
                person_id,
            )

    # 最终双保险复检（确保绝对 0 禁忌穿透）
    for style_key, txt in (("warm", warm_text), ("recommend", rec_text)):
        ok_final, _ = validate_script_zero_taboo(
            txt, taboos=guard.taboos, confirmed_contents=guard.confirmed_contents
        )
        if not ok_final:
            logger.warning(
                "followup_script_taboo_blocked person_id=%s style=%s source=final_guard",
                person_id,
                style_key,
            )
            if style_key == "warm":
                warm_text = "最近忙不忙？顺手问候一声，祝近来一切顺心。"
                warm_source = "template"
            else:
                rec_text = (
                    "最近陆续整理了一些新品，如果您近期有需要随时跟我说，"
                    "我按您的习惯帮您挑挑。"
                )
                rec_source = "template"
                final_product = None

    rec_product_out = (
        {
            "id": final_product["id"],
            "name": final_product["name"],
            "category": final_product["category"],
            "price_label": final_product.get("price_label"),
            "selling_points": final_product.get("selling_points") or "",
        }
        if final_product is not None
        else None
    )

    active_style: FollowupStyle = "recommend" if style == "recommend" else "warm"
    logger.info(
        "followup_script_generated person_id=%s style=%s warm=%s rec=%s prod=%s blocked=%s",
        person_id,
        active_style,
        warm_source,
        rec_source,
        rec_product_out is not None,
        blocked_products_count,
    )
    return {
        "person_id": person_id,
        "nickname": person.nickname,
        "active_style": active_style,
        "persona_tags": persona_tags,
        "taboos_guarded": list(guard.taboos),
        "blocked_products_count": blocked_products_count,
        "scripts": {
            "warm": {
                "style": "warm",
                "label": _STYLE_LABELS["warm"],
                "text": warm_text,
                "evidence_used": warm_evidence,
                "recommended_product": None,
                "taboo_checked": True,
                "source": warm_source,
            },
            "recommend": {
                "style": "recommend",
                "label": _STYLE_LABELS["recommend"],
                "text": rec_text,
                "evidence_used": rec_evidence,
                "recommended_product": rec_product_out,
                "taboo_checked": True,
                "source": rec_source,
            },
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
    """记录双风格跟进话术的采纳/复制反馈（零隐私写入 `telemetry_daily_rollups`）。"""
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    today = local_today()
    model_key = f"followup:{style}"
    accepted_delta = 1 if action in ("adopt", "copy") and not edited else 0
    edited_delta = 1 if edited else 0

    product_delta = 1 if product_id is not None else 0
    initial_extra = {"actions": {action: 1}, "with_product_count": product_delta}

    # 原子合并 extra_metrics JSONB，避免并发写覆盖 actions / with_product_count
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
