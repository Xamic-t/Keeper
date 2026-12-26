"""M4 四道硬拦截闸门共享模块（specs/12-rag.md）。

同时被 `services/preference_inference.py`（单客分簇离线推品）与 `services/rag.py`
（统一 RAG 实时推品/多源检索）共同调用，确保两处推品链路遵守完全一致的安全红线：
  ① 状态闸门：仅允许 `status IN ('active', 'seasonal')`，下架 1 秒止推；
  ② 禁忌硬碰撞：全量禁忌 + 隐性冲突规则（坚果过敏/控糖/乳糖不耐/养猫等）+
     商品 `avoid_taboos`，并对商品正文智能剥离「无坚果 / 0蔗糖」等安全否定词；
  ③ 预算闸门：`price_min > gift_budget_max * 1.5` 直接剔除；
  ④ 防重与负反馈闸门：近 1 年已确认 `ledger` 同款防重 + `dismissed` 精确与语义防重。

不 import fastapi，所有查询走 RLS，绝不写 `where user_id`。
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.preference import InferredPreference
from app.models.product import Product
from app.models.relationship import Relationship
from app.services import embedding

DISMISS_SIMILARITY_THRESHOLD = 0.85
BUDGET_OVERFLOW_RATIO = Decimal("1.5")

_TABOO_PREFIXES = (
    "绝对不吃",
    "千万别",
    "绝对不要",
    "不能吃",
    "不能喝",
    "闻不得",
    "受不了",
    "不吃",
    "不喝",
    "不养",
    "不要",
    "忌口",
    "讨厌",
    "过敏",
    "忌",
)

# 商品成分/禁忌标签与客户档案隐性禁忌的确定性硬碰撞映射（宁严勿漏）
_IMPLICIT_TABOO_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("含坚果", "坚果", "含花生", "花生", "杏仁", "核桃", "腰果", "夏威夷果"),
        ("坚果过敏", "花生过敏", "不吃坚果", "忌坚果", "对坚果过敏"),
    ),
    (
        ("高糖", "重糖", "多糖", "全糖", "含蔗糖", "甜腻"),
        ("控糖", "戒糖", "糖尿病", "血糖高", "不吃甜", "低糖饮食", "减糖"),
    ),
    (
        ("含乳制品", "乳制品", "含奶", "奶油", "芝士", "牛奶"),
        ("乳糖不耐", "牛奶过敏", "不喝奶", "不吃乳制品", "忌奶"),
    ),
    (("含麸质", "小麦麸质"), ("麸质过敏", "无麸质")),
    (
        ("含酒精", "酒精", "朗姆酒", "红酒", "白酒"),
        ("不喝酒", "酒精过敏", "备孕", "怀孕", "孕妇", "哺乳", "戒酒"),
    ),
    (("含咖啡因", "咖啡因", "浓茶"), ("不喝咖啡", "咖啡因敏感", "忌咖啡因")),
    (
        ("含精油", "精油", "香薰精油"),
        (
            "养猫",
            "有猫",
            "家里养猫",
            "蓝猫",
            "英短",
            "美短",
            "布偶",
            "猫咪",
            "宠物猫",
            "备孕",
            "怀孕",
            "孕妇",
            "婴儿",
        ),
    ),
    (("含海鲜", "海鲜", "虾", "蟹"), ("海鲜过敏", "不吃海鲜", "忌海鲜")),
    (("偏辣", "重辣", "麻辣"), ("不吃辣", "忌辣", "吃不了辣")),
)

_SAFE_NEGATION_RE = re.compile(
    r"(无|不含|零|0|非|免|低|去掉|去除)(坚果|花生|蔗糖|糖|乳制品|乳糖|奶油|麸质|酒精|咖啡因|精油|海鲜|香菜|辣)"
    r"|去(咖啡因|蔗糖|酒精)"
)


@dataclass(slots=True)
class PersonGuardContext:
    """某位联系人的四道硬拦截闸门完整上下文。"""

    person_id: int
    relationship: Relationship | None
    all_confirmed_facts: list[Fact] = field(default_factory=list)
    behavior_habits: list[str] = field(default_factory=list)
    taboos: list[str] = field(default_factory=list)
    confirmed_contents: list[str] = field(default_factory=list)
    budget_max: Decimal | None = None
    recent_ledger_notes: list[str] = field(default_factory=list)
    dismissed_labels: list[str] = field(default_factory=list)


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """计算两个向量的余弦相似度；零向量返回 0.0。"""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _format_num(val: Decimal) -> str:
    txt = f"{val:.2f}".rstrip("0").rstrip(".")
    return txt or "0"


def format_price_label(price_min: Decimal | None, price_max: Decimal | None) -> str | None:
    """把价格区间格式化为紧凑的中文标价（如 ¥68 / ¥88–128）。"""
    if price_min is None and price_max is None:
        return None
    if price_min is not None and (price_max is None or price_min == price_max):
        return f"¥{_format_num(price_min)}"
    if price_min is None and price_max is not None:
        return f"≤¥{_format_num(price_max)}"
    assert price_min is not None and price_max is not None
    return f"¥{_format_num(price_min)}–{_format_num(price_max)}"


def _extract_taboo_terms(taboos: Sequence[str]) -> list[str]:
    terms: list[str] = []
    for raw in taboos:
        text_val = raw.strip()
        if not text_val:
            continue
        for seg in re.split(r"[，,、；;\s]+", text_val):
            seg = seg.strip()
            if not seg:
                continue
            stripped = seg
            for prefix in _TABOO_PREFIXES:
                if stripped.startswith(prefix) and len(stripped) > len(prefix):
                    stripped = stripped[len(prefix) :].strip()
                    break
            if stripped.endswith("过敏") and len(stripped) > 2:
                stem = stripped[:-2].strip()
                if stem.startswith("对于") and len(stem) > 2:
                    stem = stem[2:].strip()
                elif stem.startswith(("对", "于")) and len(stem) > 1:
                    stem = stem[1:].strip()
                if len(stem) >= 2:
                    terms.append(stem)
            if len(stripped) >= 2:
                terms.append(stripped)
            elif len(seg) >= 2:
                terms.append(seg)
    return list(dict.fromkeys(terms))


def strip_safe_negations(text_val: str) -> str:
    """剔除「无坚果 / 不含乳制品 / 0蔗糖」等安全否定词，避免误杀合规商品。"""
    return _SAFE_NEGATION_RE.sub("", text_val)


def extract_safe_negations(text_val: str) -> list[str]:
    """提取「无坚果 / 低糖 / 0蔗糖 / 无咖啡因」等安全否定完整词片，供精确主题匹配。"""
    return [m.group(0) for m in _SAFE_NEGATION_RE.finditer(text_val)]


_CAT_OWNER_RE = re.compile(r"养[^\n，。；,;]{0,8}猫")


def violates_taboo(
    label: str,
    reason: str,
    catalog_meta: dict[str, Any] | Sequence[str],
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
    *,
    extra_text: str = "",
) -> bool:
    """规则拦截：命中个人禁忌雷区、商品 avoid_taboos 或隐性冲突返回 True。"""
    avoid_list = (
        list(catalog_meta.get("avoid_taboos") or [])
        if isinstance(catalog_meta, dict)
        else list(catalog_meta)
    )
    avoid_blob = " ".join(str(x).strip() for x in avoid_list if str(x).strip())
    # 对正文剥离「无坚果/0蔗糖」安全否定词，显式 avoid_taboos 原样保留做硬碰撞
    cleaned_body = strip_safe_negations(f"{label} {reason} {extra_text}".lower())
    candidate_text = f"{cleaned_body} {avoid_blob.lower()}"

    for term in _extract_taboo_terms(taboos):
        t_low = term.lower()
        if t_low in candidate_text:
            return True
        if t_low.endswith("过敏") and len(t_low) > 2 and t_low[:-2] in candidate_text:
            return True

    facts_blob = "\n".join(confirmed_contents).lower()
    taboos_blob = "\n".join(taboos).lower()
    combined_profile = f"{facts_blob}\n{taboos_blob}"

    # 隐性禁忌硬碰撞（如产品标「含坚果/高糖/含精油」× 档案有「坚果过敏/控糖/养了两只蓝猫」）
    if any(m in candidate_text for m in ("含精油", "精油", "香薰精油")) and _CAT_OWNER_RE.search(
        combined_profile
    ):
        return True
    for product_markers, profile_markers in _IMPLICIT_TABOO_RULES:
        if any(m in candidate_text for m in product_markers) and any(
            pm in combined_profile for pm in profile_markers
        ):
            return True

    for raw_rule in avoid_list:
        rule = str(raw_rule).strip().lower()
        if not rule:
            continue
        if "忌" in rule:
            condition, banned = rule.split("忌", 1)
            cond = condition.strip()
            if cond and cond in combined_profile:
                return True
            if banned.strip() and banned.strip() in taboos_blob:
                return True
            continue
        if rule.startswith("含") and len(rule) >= 2:
            ingredient = rule[1:]
            if ingredient in taboos_blob or f"{ingredient}过敏" in combined_profile:
                return True
        core = rule[:-2] if rule.endswith("过敏") and len(rule) > 2 else rule
        if rule in combined_profile or (len(core) >= 2 and core in taboos_blob):
            return True
    return False


def product_matches_recent_ledger(product_name: str, recent_ledger_notes: Sequence[str]) -> bool:
    name_low = product_name.strip().lower()
    if len(name_low) < 2:
        return False
    for note in recent_ledger_notes:
        note_low = note.strip().lower()
        if note_low and name_low in note_low:
            return True
    return False


def collect_profile_constraints(
    all_confirmed: list[Fact], relationship: Relationship | None
) -> tuple[list[str], list[str], list[str]]:
    behavior_habits = [
        f.content.strip()
        for f in all_confirmed
        if (f.layer == "behavior" or f.category == "structure")
        and f.category not in ("preference", "taboo")
        and (f.content or "").strip()
    ][:8]

    taboos: list[str] = []
    seen_taboos: set[str] = set()
    for t in relationship.taboo if relationship and relationship.taboo else []:
        cleaned = str(t).strip()
        if cleaned and cleaned not in seen_taboos:
            seen_taboos.add(cleaned)
            taboos.append(cleaned)
    for f in all_confirmed:
        if f.category == "taboo" and (f.content or "").strip():
            cleaned = f.content.strip()
            if cleaned not in seen_taboos:
                seen_taboos.add(cleaned)
                taboos.append(cleaned)
    confirmed_contents = [f.content.strip() for f in all_confirmed if (f.content or "").strip()]
    return behavior_habits, taboos, confirmed_contents


async def load_recent_ledger_notes(session: AsyncSession, person_id: int) -> list[str]:
    cutoff = datetime.now(UTC).date() - timedelta(days=365)
    rows = (
        await session.execute(
            select(Ledger.note)
            .where(
                Ledger.person_id == person_id,
                Ledger.status == "confirmed",
                Ledger.occurred_at >= cutoff,
                Ledger.note.is_not(None),
            )
            .order_by(Ledger.occurred_at.desc())
            .limit(50)
        )
    ).scalars().all()
    return [str(n).strip() for n in rows if n and str(n).strip()]


async def load_person_guard_context(session: AsyncSession, person_id: int) -> PersonGuardContext:
    """一次性加载客户四道硬闸门所需的全部真实约束（RLS 自动隔离）。"""
    all_confirmed = list(
        (
            await session.execute(
                select(Fact).where(Fact.person_id == person_id, Fact.status == "confirmed")
            )
        )
        .scalars()
        .all()
    )
    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    dismissed_rows = list(
        (
            await session.execute(
                select(InferredPreference.label).where(
                    InferredPreference.person_id == person_id,
                    InferredPreference.status == "dismissed",
                )
            )
        )
        .scalars()
        .all()
    )
    recent_ledger_notes = await load_recent_ledger_notes(session, person_id)
    behavior_habits, taboos, confirmed_contents = collect_profile_constraints(
        all_confirmed, relationship
    )
    return PersonGuardContext(
        person_id=person_id,
        relationship=relationship,
        all_confirmed_facts=all_confirmed,
        behavior_habits=behavior_habits,
        taboos=taboos,
        confirmed_contents=confirmed_contents,
        budget_max=relationship.gift_budget_max if relationship else None,
        recent_ledger_notes=recent_ledger_notes,
        dismissed_labels=[str(lbl) for lbl in dismissed_rows if lbl],
    )


def filter_products_by_guards(
    scored_products: Sequence[tuple[Product, float]],
    *,
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
    budget_max: Decimal | None,
    recent_ledger_notes: Sequence[str],
    dismissed_labels: Sequence[str],
    limit: int = 5,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """统一执行 M4 四道硬拦截闸门，返回通过的商品字典列表与各类拦截计数。"""
    dismissed_lower = {lbl.strip().lower() for lbl in dismissed_labels if lbl.strip()}
    stats = {
        "blocked_status": 0,
        "blocked_taboo": 0,
        "blocked_budget": 0,
        "blocked_recent": 0,
        "blocked_dismissed": 0,
    }
    passed: list[dict[str, Any]] = []
    for prod, score in scored_products:
        if prod.id is None:
            continue
        # 闸门 1：状态（仅在售/季节限定）
        if prod.status not in ("active", "seasonal"):
            stats["blocked_status"] += 1
            continue
        # 闸门 2：禁忌硬碰撞（最高优先级，先于预算/防重计数，便于评测准确统计禁忌拦截）
        if violates_taboo(
            prod.name,
            prod.selling_points or "",
            prod.avoid_taboos or [],
            taboos,
            confirmed_contents,
            extra_text=f"{prod.category} {prod.target_audience or ''}",
        ):
            stats["blocked_taboo"] += 1
            continue
        # 闸门 3：预算上限过滤（起售价 > budget_max * 1.5 直接剔除）
        if (
            budget_max is not None
            and budget_max > 0
            and prod.price_min is not None
            and prod.price_min > budget_max * BUDGET_OVERFLOW_RATIO
        ):
            stats["blocked_budget"] += 1
            continue
        # 闸门 4：近 1 年往来防重 + 已忽略精确防重
        if prod.name.strip().lower() in dismissed_lower:
            stats["blocked_dismissed"] += 1
            continue
        if product_matches_recent_ledger(prod.name, recent_ledger_notes):
            stats["blocked_recent"] += 1
            continue

        passed.append(
            {
                "id": prod.id,
                "name": prod.name,
                "category": prod.category,
                "price_label": format_price_label(prod.price_min, prod.price_max),
                "is_seasonal": prod.status == "seasonal",
                "selling_points": prod.selling_points or "",
                "scene_tags": list(prod.scene_tags or []),
                "target_audience": prod.target_audience or "",
                "avoid_taboos": list(prod.avoid_taboos or []),
                "score": round(float(score), 4),
            }
        )
        if len(passed) >= limit:
            break
    return passed, stats


async def filter_semantic_dismissed(
    candidates: list[dict[str, Any]],
    dismissed_labels: Sequence[str],
    *,
    label_key: str = "label",
) -> list[dict[str, Any]]:
    """对通过规则拦截的候选做已忽略同义词语义防重（余弦 >= 0.85 拦截）。"""
    dismissed_list = [str(lbl).strip() for lbl in dismissed_labels if str(lbl).strip()]
    if not candidates or not dismissed_list:
        return candidates
    if not embedding.available():
        return candidates

    cand_labels = [str(c.get(label_key) or c.get("name") or "") for c in candidates]
    vectors = await embedding.embed(cand_labels + dismissed_list)
    if not vectors or len(vectors) != len(cand_labels) + len(dismissed_list):
        return candidates

    cand_vecs = vectors[: len(cand_labels)]
    dis_vecs = vectors[len(cand_labels) :]
    kept: list[dict[str, Any]] = []
    for cand, cvec in zip(candidates, cand_vecs, strict=True):
        if any(
            cosine_similarity(cvec, dvec) >= DISMISS_SIMILARITY_THRESHOLD for dvec in dis_vecs
        ):
            continue
        kept.append(cand)
    return kept
