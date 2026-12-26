"""Memory 2.0：三层记忆装配、习惯演化与冲突自动迭代、夜间睡眠巩固、轻量人际关系图谱。

硬规则遵守：
  - 绝不 import fastapi（可完全脱离 HTTP 单测）
  - 所有数据库查询走 PostgreSQL RLS，绝不写 `where user_id`
  - 日志仅打印 `person_id` / `fact_id` / `relation_id`，绝不打印人名或事实原文
  - 红线：普通偏好/近况绝不自动覆盖 `taboo`（过敏/硬禁忌）或 `permanent` 事实
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.memory_v2 import EpisodicMemory, PersonRelation
from app.models.person import Person
from app.models.relationship import Relationship

logger = logging.getLogger(__name__)

# 显式演化/替换标记：出现此类措辞且与旧事实同主题时触发 supersede
_SHIFT_MARKERS: tuple[str, ...] = (
    "改喝",
    "改吃",
    "改成",
    "改为",
    "换成",
    "换到",
    "搬到",
    "搬去",
    "移居",
    "跳槽",
    "转行",
    "离职",
    "不再",
    "已经戒",
    "开始戒",
    "戒掉",
    "戒了",
    "现在只",
    "目前只",
    "最近只",
    "调整为",
    "收紧到",
    "降到",
    "提到",
    "升到",
    "从不",
    "彻底不",
    "完全不",
)

# 习惯恢复标记：仅用于 Rule 1 习惯恢复判定（habit_resumed），不进入 Rule 3 以免误伤同向强化事实
_RESUMPTION_MARKERS: tuple[str, ...] = (
    "重新开始",
    "恢复",
    "又开始",
)

# 极性反转对：(正面/嗜好词集合, 否定/戒断词集合, 主题名)
_POLARITY_CONFLICTS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (
        (
            "爱吃甜",
            "喜欢甜",
            "爱喝奶茶",
            "喜欢甜食",
            "甜品",
            "重糖",
            "高糖",
            "全糖",
            "蛋糕",
            "奶茶",
        ),
        ("控糖", "戒糖", "无糖", "0蔗糖", "零蔗糖", "不吃甜", "少糖", "糖尿病", "血糖高", "减糖"),
        "sugar_habit",
    ),
    (
        ("爱喝咖啡", "喜欢咖啡", "喝美式", "喝拿铁", "黑咖", "手冲咖啡", "冷萃", "咖啡"),
        (
            "戒咖啡",
            "不喝咖啡",
            "忌咖啡",
            "咖啡因敏感",
            "不再喝咖啡",
            "改喝白茶",
            "改喝茶",
            "改喝花茶",
        ),
        "caffeine_habit",
    ),
    (
        ("爱吃辣", "喜欢辣", "无辣不欢", "重辣", "麻辣", "嗜辣", "偏辣"),
        ("不吃辣", "戒辣", "忌辣", "吃不了辣", "清淡饮食", "改吃清淡"),
        "spicy_habit",
    ),
    (
        (
            "爱喝酒",
            "喜欢红酒",
            "喜欢白酒",
            "喝红酒",
            "喝白酒",
            "干红",
            "红酒",
            "白酒",
            "威士忌",
            "精酿",
            "喝酒",
        ),
        ("戒酒", "不喝酒", "忌酒", "滴酒不沾", "不再喝酒", "备孕", "怀孕", "孕妇"),
        "alcohol_habit",
    ),
    (
        ("晚睡", "熬夜", "夜猫子", "12点后睡", "一点才睡", "两点才睡"),
        ("早睡", "十点半睡", "十一点前睡", "规律作息", "不熬夜", "戒熬夜"),
        "sleep_schedule",
    ),
    (
        ("香薰精油", "喜欢精油", "点香薰", "用精油"),
        ("养猫", "刚养猫", "不能用精油", "停用精油"),
        "pet_essential_oil",
    ),
    (
        ("爱喝绿茶", "只喝绿茶", "喝龙井", "喝铁观音"),
        (
            "改喝白茶",
            "改喝老白茶",
            "改喝普洱",
            "改喝熟普",
            "不再喝绿茶",
            "不喝绿茶",
            "胃寒不喝绿茶",
        ),
        "tea_shift",
    ),
    (
        ("爱喝奶茶", "喜欢喝奶茶", "每天一杯奶茶"),
        ("戒奶茶", "不喝奶茶", "改喝无糖茶", "改喝白茶", "控糖"),
        "milktea_habit",
    ),
)

# 排他性单值槽位：新旧事实命中同一槽位且内容实质不同（如搬家城市、跳槽公司、预算区间、婚姻状态）
_EXCLUSIVE_SLOTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "residence_city",
        re.compile(r"(住在|定居|搬到|搬去|移居|常驻|在)(北京|上海|广州|深圳|杭州|成都|南京|苏州|武汉|西安|重庆|厦门|宁波|长沙|青岛|天津|香港|新加坡)"),
    ),
    (
        "gift_budget",
        re.compile(r"(预算|价位|送礼预算|单份预算)[^，。；;\n]{0,8}(\d{2,5})\s*(元|块|以内|左右|上下)?"),
    ),
    (
        "employer",
        re.compile(
            r"(在|跳槽到|入职|就职于|转到|去了)"
            r"([\u4e00-\u9fffA-Za-z0-9]{2,14}(?:公司|集团|科技|资本|律所|医院|银行|工作室|传媒|商贸))"
        ),
    ),
    (
        "marital_stage",
        re.compile(r"(单身|恋爱中|刚订婚|订婚了|刚结婚|已婚|领证了|刚怀孕|备孕中|二胎|刚生完|产后|离异)"),
    ),
)

# 主题聚类关键词（供夜间睡眠巩固提取 key_topics）
_TOPIC_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("茶饮偏好", ("白茶", "普洱", "龙井", "乌龙", "花茶", "茶叶", "喝茶", "茶饮")),
    ("饮食与控糖", ("控糖", "戒糖", "无糖", "甜食", "吃辣", "清淡", "咖啡", "奶茶", "饮食")),
    ("健康与作息", ("熬夜", "早睡", "失眠", "体检", "胃", "过敏", "备孕", "怀孕", "健身")),
    ("送礼与预算", ("预算", "礼盒", "伴手礼", "送礼", "生日", "中秋", "节礼")),
    ("工作与事业", ("公司", "跳槽", "创业", "项目", "出差", "团队", "采购", "合作")),
    ("家庭与宠物", ("孩子", "父母", "长辈", "结婚", "搬家", "装修", "养猫", "养狗", "宠物")),
)

# 同域饮品/饮食显式切换词（仅在出现 _SHIFT_MARKERS 时跨子项生效；饮品按子域拆分避免误伤并存习惯）
_DOMAIN_CLUSTERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "tea",
        (
            "白茶", "绿茶", "红茶", "龙井", "普洱", "熟普",
            "生普", "乌龙", "花茶", "岩茶", "铁观音", "茶",
        ),
    ),
    ("coffee", ("咖啡", "拿铁", "美式", "冷萃", "手冲", "黑咖", "挂耳")),
    (
        "alcohol",
        ("红酒", "白酒", "干红", "威士忌", "精酿", "洋酒", "清酒", "果酒", "梅子酒", "喝酒"),
    ),
    ("milktea", ("奶茶",)),
    ("diet", ("甜食", "甜品", "糖", "辣", "麻辣", "清淡", "海鲜", "烧烤", "烘焙", "轻食")),
    ("sleep", ("熬夜", "晚睡", "早睡", "失眠", "作息")),
    ("budget", ("预算", "价位", "元", "块")),
    ("location", ("住", "定居", "搬", "常驻", "城市")),
    ("career", ("公司", "跳槽", "创业", "离职", "入职", "工作")),
)

_TRAVEL_MARKERS: tuple[str, ...] = ("出差", "旅游", "开会", "路过", "团建")
_CLAUSE_DELIM_RE = re.compile(r"[，,。；;\n]")

_RELATION_LABELS: dict[str, str] = {
    "referrer": "推荐人",
    "referred_by": "被推荐人",
    "partner": "合伙人",
    "spouse": "配偶",
    "family": "家人",
    "colleague": "同事",
    "boss": "上级",
    "subordinate": "下属",
    "friend": "好友",
    "supplier": "供应商",
    "client": "客户",
}


@dataclass(slots=True)
class ConflictDecision:
    """单对旧事实与新事实的冲突判定结果。"""

    is_conflict: bool
    reason: str = ""
    slot: str = ""


@dataclass(slots=True)
class ConflictResolutionResult:
    """一次冲突消解写入结果（保留完整 superseded_by 审计链）。"""

    new_fact_id: int | None
    superseded_fact_ids: list[int] = field(default_factory=list)
    reasons: dict[int, str] = field(default_factory=dict)
    audit_chain: list[dict[str, Any]] = field(default_factory=list)


def _norm(text_val: str) -> str:
    return re.sub(r"\s+", "", (text_val or "").strip()).lower()


def _detect_domains(text_val: str) -> set[str]:
    low = _norm(text_val)
    hits: set[str] = set()
    for domain, words in _DOMAIN_CLUSTERS:
        # 避免「奶茶」子串误命中 tea 域的裸字「茶」
        haystack = low.replace("奶茶", "") if domain == "tea" else low
        if any(w in haystack for w in words):
            hits.add(domain)
    return hits


def _has_shift_marker(text_val: str) -> bool:
    low = _norm(text_val)
    return any(m in low for m in _SHIFT_MARKERS)


def _has_resumption_marker(text_val: str) -> bool:
    low = _norm(text_val)
    return any(m in low for m in _RESUMPTION_MARKERS)


def _extract_slot_value(text_val: str, slot_name: str, pattern: re.Pattern[str]) -> str | None:
    raw = text_val or ""
    if slot_name == "residence_city":
        for m in pattern.finditer(raw):
            if m.group(1) == "在":
                # 找到所在分句，避免把「在上海出差/旅游/开会/路过/团建」误判为迁居
                left = max(
                    (d.end() for d in _CLAUSE_DELIM_RE.finditer(raw[: m.start()])), default=0
                )
                right_match = _CLAUSE_DELIM_RE.search(raw, m.end())
                right = right_match.start() if right_match else len(raw)
                clause = raw[left:right]
                if any(marker in clause for marker in _TRAVEL_MARKERS):
                    continue
            return m.group(2)
        return None
    m = pattern.search(raw)
    if not m:
        return None
    if slot_name == "gift_budget":
        return m.group(2)
    if slot_name == "employer":
        return m.group(2)
    return m.group(1)


def detect_fact_conflict(
    old_content: str,
    old_category: str,
    new_content: str,
    new_category: str,
) -> ConflictDecision:
    """判断新事实是否与旧事实发生习惯演化/状态冲突。

    核心红线：
      1. 普通偏好/近况/情绪绝不自动覆盖 `taboo`（过敏/硬禁忌）或 `permanent` 事实。
      2. 无排他/切换词的并存偏好（如「喜欢白茶」+「喜欢听音乐」或「也喜欢乌龙茶」）不误判冲突。
    """
    old_norm = _norm(old_content)
    new_norm = _norm(new_content)
    if not old_norm or not new_norm or old_norm == new_norm:
        return ConflictDecision(is_conflict=False)

    # 红线 1：硬禁忌（taboo）绝不允许被任何新事实（含其他 taboo）自动覆盖
    if old_category == "taboo":
        return ConflictDecision(is_conflict=False)
    # 永久属性不可被临时近况/情绪/一般偏好覆盖
    if old_category == "permanent" and new_category not in ("permanent", "structure"):
        return ConflictDecision(is_conflict=False)

    # 规则 1：极性反转（爱吃甜 -> 控糖/戒糖，爱喝咖啡 -> 戒咖啡/改喝白茶，晚睡 -> 早睡 等）
    for pos_words, neg_words, topic in _POLARITY_CONFLICTS:
        old_pos = any(w in old_norm for w in pos_words)
        old_neg = any(w in old_norm for w in neg_words)
        new_pos = any(w in new_norm for w in pos_words)
        new_neg = any(w in new_norm for w in neg_words)
        if old_pos and not old_neg and new_neg:
            return ConflictDecision(
                is_conflict=True,
                reason=f"habit_polarity_reversed:{topic}",
                slot=topic,
            )
        # 反向演化（如以前戒辣/不喝咖啡/不喝酒，现在重新开始喝/吃且带显式恢复/替换词）
        if (
            old_neg
            and not new_neg
            and new_pos
            and (_has_shift_marker(new_content) or _has_resumption_marker(new_content))
        ):
            return ConflictDecision(
                is_conflict=True,
                reason=f"habit_resumed:{topic}",
                slot=topic,
            )

    # 规则 2：排他性单值槽位（居住城市、预算金额、就职公司、婚育阶段）
    for slot_name, pattern in _EXCLUSIVE_SLOTS:
        old_val = _extract_slot_value(old_content, slot_name, pattern)
        new_val = _extract_slot_value(new_content, slot_name, pattern)
        if old_val and new_val and old_val != new_val:
            return ConflictDecision(
                is_conflict=True,
                reason=f"exclusive_slot_updated:{slot_name}:{old_val}->{new_val}",
                slot=slot_name,
            )

    # 规则 3：新事实带显式替换/演化标记（改喝/换成/不再/现在只），且与旧事实共享同一习惯域
    if _has_shift_marker(new_content):
        shared_domains = _detect_domains(old_content) & _detect_domains(new_content)
        if shared_domains:
            domain = sorted(shared_domains)[0]
            return ConflictDecision(
                is_conflict=True,
                reason=f"explicit_shift:{domain}",
                slot=domain,
            )

    return ConflictDecision(is_conflict=False)


def resolve_fact_conflicts_offline(
    facts_timeline: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """纯内存离线回放一条按时间排序的事实流，计算每条事实的 `superseded_by` 审计链。

    输入每项格式：`{"id": int, "content": str, "category": str, "status": "confirmed"}`。
    同时供单测与 `memory_conflict_suite.py` 复用，与数据库服务共享同一判定内核。
    """
    state: list[dict[str, Any]] = []
    audit_chain: list[dict[str, Any]] = []

    for raw in facts_timeline:
        item = {
            "id": int(raw["id"]),
            "content": str(raw["content"]),
            "category": str(raw.get("category") or "preference"),
            "status": str(raw.get("status") or "confirmed"),
            "superseded_by": raw.get("superseded_by"),
            "conflicts_with_fact_id": raw.get("conflicts_with_fact_id"),
        }
        if item["status"] == "confirmed" and item["superseded_by"] is None:
            for prev in state:
                if (
                    prev["id"] == item["id"]
                    or prev["status"] != "confirmed"
                    or prev["superseded_by"] is not None
                ):
                    continue
                decision = detect_fact_conflict(
                    prev["content"],
                    prev["category"],
                    item["content"],
                    item["category"],
                )
                if decision.is_conflict:
                    prev["superseded_by"] = item["id"]
                    if item["conflicts_with_fact_id"] is None:
                        item["conflicts_with_fact_id"] = prev["id"]
                    audit_chain.append(
                        {
                            "old_fact_id": prev["id"],
                            "new_fact_id": item["id"],
                            "reason": decision.reason,
                            "slot": decision.slot,
                        }
                    )
        state.append(item)

    active = [f for f in state if f["status"] == "confirmed" and f["superseded_by"] is None]
    superseded = [f for f in state if f["superseded_by"] is not None]
    return {
        "all_facts": state,
        "active_facts": active,
        "superseded_facts": superseded,
        "audit_chain": audit_chain,
    }


async def resolve_fact_conflict(
    session: AsyncSession,
    *,
    new_fact: Fact,
    candidate_facts: Sequence[Fact] | None = None,
    auto_commit: bool = False,
) -> ConflictResolutionResult:
    """为新确认的事实自动检测并标记被替代的旧习惯（写 `superseded_by = new_fact.id`）。

    不删除旧事实，保留完整历史审计链。查询走 RLS，不写 `where user_id`。
    """
    if new_fact.id is None:
        await session.flush()
    assert new_fact.id is not None

    # 已被更晚事实替代的旧记录不得再反向替代其他记录（防止乱序调用形成 A↔B 环）
    if new_fact.superseded_by is not None or new_fact.status != "confirmed":
        return ConflictResolutionResult(new_fact_id=new_fact.id)

    if candidate_facts is None:
        stmt = (
            select(Fact)
            .where(
                Fact.person_id == new_fact.person_id,
                Fact.status == "confirmed",
                Fact.superseded_by.is_(None),
                Fact.id != new_fact.id,
            )
            .order_by(Fact.created_at.asc())
        )
        candidates = list((await session.execute(stmt)).scalars().all())
    else:
        candidates = [
            f
            for f in candidate_facts
            if f.id != new_fact.id and f.status == "confirmed" and f.superseded_by is None
        ]

    result = ConflictResolutionResult(new_fact_id=new_fact.id)
    for old_fact in candidates:
        decision = detect_fact_conflict(
            old_fact.content,
            old_fact.category,
            new_fact.content,
            new_fact.category,
        )
        if not decision.is_conflict or old_fact.id is None:
            continue
        old_fact.superseded_by = new_fact.id
        session.add(old_fact)
        if new_fact.conflicts_with_fact_id is None:
            new_fact.conflicts_with_fact_id = old_fact.id
            session.add(new_fact)
        result.superseded_fact_ids.append(old_fact.id)
        result.reasons[old_fact.id] = decision.reason
        result.audit_chain.append(
            {
                "old_fact_id": old_fact.id,
                "new_fact_id": new_fact.id,
                "reason": decision.reason,
                "slot": decision.slot,
            }
        )

    if result.superseded_fact_ids:
        logger.info(
            "fact_conflict_resolved person_id=%s new_fact_id=%s superseded_count=%s",
            new_fact.person_id,
            new_fact.id,
            len(result.superseded_fact_ids),
        )
        if auto_commit:
            await session.commit()
        else:
            await session.flush()
    return result


def _serialize_fact_item(fact: Fact) -> dict[str, Any]:
    return {
        "id": fact.id or 0,
        "content": fact.content,
        "category": fact.category,
        "weight": round(float(fact.weight), 4),
        "confidence": round(float(fact.confidence), 4),
        "layer": fact.layer,
        "scene_role": fact.scene_role,
        "superseded_by": fact.superseded_by,
        "conflicts_with_fact_id": fact.conflicts_with_fact_id,
        "created_at": fact.created_at.isoformat() if fact.created_at else None,
    }


def assemble_memory_layers_from_records(
    *,
    person: Person,
    relationship: Relationship | None,
    facts: Sequence[Fact],
    episodes: Sequence[EpisodicMemory],
    relations: Sequence[dict[str, Any]] = (),
    include_superseded: bool = False,
) -> dict[str, Any]:
    """纯函数：把人物档案、事实、情景摘要、关系边装配为三层记忆结构。"""
    confirmed_facts = [f for f in facts if f.status == "confirmed"]
    active_facts = [f for f in confirmed_facts if f.superseded_by is None]
    superseded_facts = [f for f in confirmed_facts if f.superseded_by is not None]

    # Layer 1: Core（身份 + 关系底座 + 硬禁忌 + 永久/结构锚点）
    taboo_items: list[str] = []
    if relationship and relationship.taboo:
        for t in relationship.taboo:
            clean = str(t).strip()
            if clean and clean not in taboo_items:
                taboo_items.append(clean)
    for f in active_facts:
        if f.category == "taboo":
            clean = f.content.strip()
            if clean and clean not in taboo_items:
                taboo_items.append(clean)

    anchor_facts = [
        _serialize_fact_item(f)
        for f in active_facts
        if f.category in ("permanent", "structure")
    ]
    core_layer: dict[str, Any] = {
        "person_id": person.id or 0,
        "nickname": person.nickname,
        "aliases": list(person.aliases or []),
        "subject_type": person.subject_type,
        "persona_tags": list(person.persona_tags or []),
        "summary": person.summary,
        "stage": relationship.stage if relationship else "new",
        "circle": relationship.circle if relationship else "core",
        "roles": list(relationship.roles or []) if relationship else [],
        "value_tier": relationship.value_tier if relationship else "unknown",
        "birthday_solar": (
            relationship.birthday_solar.isoformat()
            if relationship and relationship.birthday_solar
            else None
        ),
        "gift_budget_min": (
            float(relationship.gift_budget_min)
            if relationship and relationship.gift_budget_min is not None
            else None
        ),
        "gift_budget_max": (
            float(relationship.gift_budget_max)
            if relationship and relationship.gift_budget_max is not None
            else None
        ),
        "taboos": taboo_items,
        "anchor_facts": anchor_facts,
    }

    # Layer 2: Semantic（当前有效且未被替代的语义记忆，按权重与时间倒序）
    ordered_active = sorted(
        active_facts,
        key=lambda f: (
            0 if f.category == "taboo" else 1,
            -float(f.weight),
            -(f.created_at.timestamp() if f.created_at else 0.0),
        ),
    )
    semantic_layer: dict[str, Any] = {
        "active_count": len(ordered_active),
        "superseded_count": len(superseded_facts),
        "facts": [_serialize_fact_item(f) for f in ordered_active],
    }
    if include_superseded:
        semantic_layer["superseded_facts"] = [_serialize_fact_item(f) for f in superseded_facts]

    # Layer 3: Episodic（按时间线排序的情景记忆巩固摘要）
    ordered_episodes = sorted(
        episodes,
        key=lambda ep: (ep.period_end, ep.period_start),
        reverse=True,
    )
    episodic_layer: list[dict[str, Any]] = [
        {
            "id": ep.id or 0,
            "period_start": ep.period_start.isoformat(),
            "period_end": ep.period_end.isoformat(),
            "summary": ep.summary,
            "key_topics": list(ep.key_topics or []),
            "source_count": ep.source_count,
            "updated_at": ep.updated_at.isoformat() if ep.updated_at else None,
        }
        for ep in ordered_episodes
    ]

    return {
        "person_id": person.id or 0,
        "core": core_layer,
        "semantic": semantic_layer,
        "episodic": episodic_layer,
        "relations": list(relations),
    }


async def build_person_memory_layers(
    session: AsyncSession,
    person_id: int,
    *,
    include_superseded: bool = False,
) -> dict[str, Any]:
    """装配某位联系人的三层记忆（Core + Semantic 有效事实 + Episodic 时间线 + 关系边）。"""
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    rel = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()

    facts = list(
        (
            await session.execute(
                select(Fact)
                .where(Fact.person_id == person_id, Fact.status == "confirmed")
                .order_by(Fact.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    episodes = list(
        (
            await session.execute(
                select(EpisodicMemory)
                .where(EpisodicMemory.person_id == person_id)
                .order_by(EpisodicMemory.period_end.desc(), EpisodicMemory.period_start.desc())
                .limit(24)
            )
        )
        .scalars()
        .all()
    )
    relations = await list_person_relations_with_context(session, person_id)
    return assemble_memory_layers_from_records(
        person=person,
        relationship=rel,
        facts=facts,
        episodes=episodes,
        relations=relations,
        include_superseded=include_superseded,
    )


def extract_key_topics(texts: Sequence[str], *, limit: int = 5) -> list[str]:
    """从一组已确认事实里提取确定性中文主题标签（零幻觉）。"""
    blob = " ".join(texts)
    scored: list[tuple[int, str]] = []
    for label, keywords in _TOPIC_KEYWORDS:
        hits = sum(1 for kw in keywords if kw in blob)
        if hits > 0:
            scored.append((hits, label))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [label for _, label in scored[:limit]]


def build_episodic_summary_text(
    facts: Sequence[Fact],
    *,
    period_start: date,
    period_end: date,
) -> tuple[str, list[str]]:
    """把时间窗内的已确认事实压缩成忠实于原事实的情景记忆摘要（不编造任何内容）。"""
    if not facts:
        return "", []
    active = [f for f in facts if f.superseded_by is None]
    superseded = [f for f in facts if f.superseded_by is not None]
    topics = extract_key_topics([f.content for f in facts])

    highlights: list[str] = []
    taboos = [f.content.strip() for f in active if f.category == "taboo"]
    if taboos:
        highlights.append(f"禁忌提醒：{'；'.join(taboos[:3])}")
    prefs = [f.content.strip() for f in active if f.category in ("preference", "structure")]
    if prefs:
        highlights.append(f"偏好与特征：{'；'.join(prefs[:4])}")
    situations = [f.content.strip() for f in active if f.category in ("situation", "mood")]
    if situations:
        highlights.append(f"近期动态：{'；'.join(situations[:3])}")
    if superseded:
        highlights.append(f"期间迭代更新了 {len(superseded)} 条历史习惯记录")

    header = (
        f"{period_start.isoformat()} 至 {period_end.isoformat()}"
        f"（共 {len(facts)} 条已确认记录）："
    )
    body = "。".join(highlights) if highlights else f"记录了 {len(facts)} 条有效事实"
    return f"{header}{body}。", topics


async def consolidate_person_memories(
    session: AsyncSession,
    *,
    user_id: int,
    person_id: int | None = None,
    window_days: int = 30,
    as_of: date | None = None,
) -> list[EpisodicMemory]:
    """夜间睡眠巩固（Sleep Consolidation）：把窗口内已确认事实沉淀为 `episodic_memories`。

    幂等：同一 `(person_id, period_start, period_end)` 重复执行会更新而非重复插入。
    """
    today = as_of or datetime.now(UTC).date()
    span = max(1, min(int(window_days), 365))
    period_end = today
    period_start = today - timedelta(days=span - 1)
    start_dt = datetime(period_start.year, period_start.month, period_start.day, tzinfo=UTC)
    next_day = period_end + timedelta(days=1)
    end_dt = datetime(next_day.year, next_day.month, next_day.day, tzinfo=UTC)

    if person_id is not None:
        person = await session.get(Person, person_id)
        if person is None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
        target_ids = [person_id]
    else:
        rows = (
            await session.execute(select(Person.id).where(Person.status == "confirmed"))
        ).scalars().all()
        target_ids = [int(pid) for pid in rows if pid is not None]

    consolidated: list[EpisodicMemory] = []
    for pid in target_ids:
        facts = list(
            (
                await session.execute(
                    select(Fact)
                    .where(
                        Fact.person_id == pid,
                        Fact.status == "confirmed",
                        Fact.created_at >= start_dt,
                        Fact.created_at < end_dt,
                    )
                    .order_by(Fact.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        if not facts:
            continue
        summary, topics = build_episodic_summary_text(
            facts,
            period_start=period_start,
            period_end=period_end,
        )
        existing = (
            await session.execute(
                select(EpisodicMemory).where(
                    EpisodicMemory.person_id == pid,
                    EpisodicMemory.period_start == period_start,
                    EpisodicMemory.period_end == period_end,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.summary = summary
            existing.key_topics = topics
            existing.source_count = len(facts)
            existing.updated_at = datetime.now(UTC)
            session.add(existing)
            consolidated.append(existing)
        else:
            ep = EpisodicMemory(
                user_id=user_id,
                person_id=pid,
                period_start=period_start,
                period_end=period_end,
                summary=summary,
                key_topics=topics,
                source_count=len(facts),
            )
            session.add(ep)
            consolidated.append(ep)

    await session.commit()
    for ep in consolidated:
        await session.refresh(ep)
    logger.info(
        "memory_consolidated person_id=%s count=%s window_days=%s",
        person_id,
        len(consolidated),
        span,
    )
    return consolidated


async def add_person_relation(
    session: AsyncSession,
    *,
    user_id: int,
    source_person_id: int,
    target_person_id: int,
    relation_type: str,
    note: str = "",
    confidence: float = 1.0,
) -> PersonRelation:
    """新建一条联系人之间的轻量关系边（拒绝自环与重复边，越权返回 404）。"""
    if source_person_id == target_person_id:
        raise AppError(ErrorCode.VALIDATION_ERROR, "不能把联系人与自己建立关系", status_code=400)
    cleaned_type = relation_type.strip()
    if not cleaned_type or len(cleaned_type) > 40:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "关系类型长度须在 1 到 40 字之间",
            status_code=400,
        )

    src = await session.get(Person, source_person_id)
    dst = await session.get(Person, target_person_id)
    if src is None or dst is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到关联的联系人", status_code=404)

    existing = (
        await session.execute(
            select(PersonRelation).where(
                PersonRelation.source_person_id == source_person_id,
                PersonRelation.target_person_id == target_person_id,
                PersonRelation.relation_type == cleaned_type,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(ErrorCode.CONFLICT, "该关系边已存在", status_code=409)

    edge = PersonRelation(
        user_id=user_id,
        source_person_id=source_person_id,
        target_person_id=target_person_id,
        relation_type=cleaned_type,
        note=(note or "").strip(),
        confidence=max(0.0, min(float(confidence), 1.0)),
    )
    session.add(edge)
    await session.commit()
    await session.refresh(edge)
    logger.info(
        "person_relation_created relation_id=%s source_person_id=%s target_person_id=%s",
        edge.id,
        source_person_id,
        target_person_id,
    )
    return edge


async def delete_person_relation(
    session: AsyncSession,
    *,
    person_id: int,
    relation_id: int,
) -> None:
    """删除与该联系人相关的一条关系边。"""
    edge = await session.get(PersonRelation, relation_id)
    if edge is None or person_id not in (edge.source_person_id, edge.target_person_id):
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条关系记录", status_code=404)
    await session.delete(edge)
    await session.commit()
    logger.info("person_relation_deleted relation_id=%s person_id=%s", relation_id, person_id)


async def list_person_relations_with_context(
    session: AsyncSession,
    person_id: int,
) -> list[dict[str, Any]]:
    """查询某位联系人的全部出边/入边，并附带对端联系人的档案上下文。"""
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    edges = list(
        (
            await session.execute(
                select(PersonRelation)
                .where(
                    or_(
                        PersonRelation.source_person_id == person_id,
                        PersonRelation.target_person_id == person_id,
                    )
                )
                .order_by(PersonRelation.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if not edges:
        return []

    peer_ids = {
        edge.target_person_id if edge.source_person_id == person_id else edge.source_person_id
        for edge in edges
    }
    peers = list(
        (await session.execute(select(Person).where(Person.id.in_(peer_ids)))).scalars().all()
    )
    peer_map = {p.id: p for p in peers if p.id is not None}

    items: list[dict[str, Any]] = []
    for edge in edges:
        is_outgoing = edge.source_person_id == person_id
        peer_id = edge.target_person_id if is_outgoing else edge.source_person_id
        peer = peer_map.get(peer_id)
        items.append(
            {
                "id": edge.id or 0,
                "source_person_id": edge.source_person_id,
                "target_person_id": edge.target_person_id,
                "direction": "outgoing" if is_outgoing else "incoming",
                "relation_type": edge.relation_type,
                "relation_label": _RELATION_LABELS.get(edge.relation_type, edge.relation_type),
                "note": edge.note,
                "confidence": round(float(edge.confidence), 4),
                "peer_person_id": peer_id,
                "peer_nickname": peer.nickname if peer else "",
                "peer_subject_type": peer.subject_type if peer else "personal",
                "peer_persona_tags": list(peer.persona_tags or []) if peer else [],
                "peer_summary": (peer.summary or "")[:120] if peer else "",
                "created_at": edge.created_at.isoformat() if edge.created_at else None,
            }
        )
    return items
