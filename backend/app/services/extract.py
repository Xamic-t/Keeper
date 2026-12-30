"""抽取：把一张截图 / 一段话，变成待确认的事实、事件、往来。

对应文档：specs/04-extract.md

三步走（识别 → 归属 → 抽取）在 prompt 里完成，代码只负责：
  ① 挑候选人（最近活跃的 20 个）
  ② 调模型、校验输出（不合格的条目直接丢）
  ③ 落库成 pending 态记录 + 写审计

**抽错比不抽更糟**，所以：没有 evidence 的条目一律丢，置信度低的只进确认队列。
"""

import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.db import scoped_session
from app.models.event import Event
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.user import User
from app.services import asr, denoise, rag, storage
from app.services import person as person_service
from app.services.event import default_rrule
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v9"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
_TAG_HINT_PREFIXES = (
    "平时喜欢",
    "平时爱喝",
    "平时爱吃",
    "喜欢喝",
    "喜欢吃",
    "喜欢",
    "爱喝",
    "爱吃",
    "平时",
    "偏爱",
    "做",
)

# category → 半衰期（天）。None = 永久不衰减
HALF_LIFE: dict[str, int | None] = {
    "permanent": None,
    "taboo": 540,
    "structure": 365,
    "preference": 180,
    "situation": 60,
    "mood": 14,
}

FACT_CATEGORIES = set(HALF_LIFE)
FACT_LAYERS = {"meta", "behavior", "attitude"}
SCENE_ROLES = {"emotional_care", "busy_hold", "advice_seek", "social_opening", "none"}
EVENT_TYPES = {"birthday", "payment_due", "custom"}
LEDGER_KINDS = {"tip", "order", "gift", "payment", "refund"}
HIGH_RISK_FACT_CATEGORIES = frozenset({"taboo"})
HIGH_RISK_EVENT_TYPES = frozenset({"birthday", "anniversary"})

MAX_SEGMENTS = 60


def build_fact_written_item(fact: Fact, person_name: str | None) -> dict[str, Any]:
    """构造单条事实的标准 written_items 结构（禁忌标高风险供对话摘要卡印章红高亮）。"""
    return {
        "entity_type": "fact",
        "id": int(fact.id or 0),
        "person_id": fact.person_id,
        "person_name": person_name,
        "category": fact.category,
        "is_high_risk": fact.category in HIGH_RISK_FACT_CATEGORIES,
        "summary": fact.content,
    }


def build_event_written_item(event: Event, person_name: str | None) -> dict[str, Any]:
    """构造单条事件的标准 written_items 结构（生日/纪念日标高风险）。"""
    occurs = event.occurs_on.isoformat() if event.occurs_on else ""
    summary = f"{event.title}（{occurs}）" if occurs else event.title
    return {
        "entity_type": "event",
        "id": int(event.id or 0),
        "person_id": event.person_id,
        "person_name": person_name,
        "category": event.type,
        "is_high_risk": event.type in HIGH_RISK_EVENT_TYPES,
        "summary": summary,
    }


def build_ledger_written_item(entry: Ledger, person_name: str | None) -> dict[str, Any]:
    """构造单笔往来的标准 written_items 结构（金额/礼尚往来一律标高风险）。"""
    arrow = "收" if entry.direction == "in" else "给"
    note_suffix = f"（{entry.note}）" if entry.note else ""
    summary = f"{arrow} ¥{entry.amount} · {entry.kind}{note_suffix}"
    return {
        "entity_type": "ledger",
        "id": int(entry.id or 0),
        "person_id": entry.person_id,
        "person_name": person_name,
        "category": entry.kind,
        "is_high_risk": True,
        "summary": summary,
    }


def build_written_items(
    facts: Sequence[Fact],
    events: Sequence[Event],
    ledgers: Sequence[Ledger],
    *,
    person_names: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """把本次直写入档的事实/事件/往来统一汇总为标准 written_items 列表。"""
    names = person_names or {}
    items: list[dict[str, Any]] = []
    for fact in facts:
        items.append(build_fact_written_item(fact, names.get(fact.person_id)))
    for ev in events:
        pname = names.get(ev.person_id) if ev.person_id is not None else None
        items.append(build_event_written_item(ev, pname))
    for entry in ledgers:
        items.append(build_ledger_written_item(entry, names.get(entry.person_id)))
    return items


@dataclass(slots=True)
class PriorContext:
    """同批多图串联时，上一张截图传递给下一张的上下文（仅辅助判断延续，不强制覆盖）。"""

    person_id: int | None = None
    detected_name: str | None = None
    last_segments: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class FactDraft:
    content: str
    category: str
    confidence: float
    evidence: str
    half_life_days: int | None
    # D-28：三层数据；模型没给就留 null（确认页可以补）
    layer: str | None = None
    # v7：仅 structure/preference 可选短词标签提示（≤8 字）
    tag_hint: str | None = None
    # v8（迁移 0033）：需求感知场景子角色 + 客观忙事预计结束日
    scene_role: str | None = None
    ends_at: date | None = None


@dataclass(slots=True)
class SegmentDraft:
    speaker: str
    content: str
    said_at: datetime | None = None


@dataclass(slots=True)
class EventDraft:
    type: str
    title: str
    occurs_on: date
    confidence: float
    evidence: str
    lunar: dict[str, Any] | None = None


@dataclass(slots=True)
class LedgerDraft:
    direction: str
    kind: str
    amount: Decimal
    occurred_at: date
    confidence: float
    evidence: str
    note: str | None = None


@dataclass(slots=True)
class ExtractionResult:
    """抽取结果。空结果也是合法结果。"""

    person_id: int | None = None
    # D-11：模型从截图里读到的「对方是谁」，候选里没命中时用来建新人
    detected_name: str | None = None
    detected_name_confidence: float | None = None
    # v5（docs/50 D1）：投喂时先判哥姐/客户，默认客户；只用于**新建人**
    detected_role: str = "customer"
    # v8（模块 2）：从原文明确证据提取的人物身份/人群小标签
    persona_tags: list[str] = field(default_factory=list)
    is_chat: bool = True
    segments: list[SegmentDraft] = field(default_factory=list)
    facts: list[FactDraft] = field(default_factory=list)
    events: list[EventDraft] = field(default_factory=list)
    ledgers: list[LedgerDraft] = field(default_factory=list)
    # v1.1.0（模块 1 极简直写 + 一键撤销回执）
    extraction_log_id: int | None = None
    auto_applied_count: int = 0
    applied_summary: dict[str, Any] = field(default_factory=dict)
    written_items: list[dict[str, Any]] = field(default_factory=list)


def build_prompt(
    candidates: list[dict[str, Any]],
    kind: str,
    *,
    prior_context: PriorContext | None = None,
    reference_date: date | None = None,
) -> str:
    """把候选人、参考日期、可选同批前图上下文和材料类型塞进模板。模板缺失是部署错误，直接 500。"""
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_extract.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.error("prompt template missing path=%s", template_path.name)
        raise AppError(
            ErrorCode.INTERNAL_ERROR, "抽取模板缺失，请检查部署", status_code=500
        ) from exc

    candidates_json = json.dumps(candidates, ensure_ascii=False, indent=2)
    prior_block = ""
    if prior_context and (
        prior_context.person_id is not None
        or prior_context.detected_name
        or prior_context.last_segments
    ):
        prior_payload = {
            "person_id": prior_context.person_id,
            "detected_name": prior_context.detected_name,
            "last_segments": prior_context.last_segments[-3:],
        }
        prior_block = (
            "## 上一张同批截图的上下文（仅用于判断是否为同一对话翻页延续，"
            "不确定的话 person_id 仍填 null）\n\n"
            f"```json\n{json.dumps(prior_payload, ensure_ascii=False, indent=2)}\n```\n"
        )
    ref_day = (reference_date or local_today()).isoformat()
    extra = "候选列表为空——这是第一个联系人，person_id 请返回 null。" if not candidates else ""
    rendered = (
        template.replace("{candidates}", candidates_json)
        .replace("{prior_context}", prior_block)
        .replace("{reference_date}", ref_day)
    )
    return rendered + f"\n\n材料类型：{kind}。{extra}\n"


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, 0.0), 1.0)


def _as_date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    return None


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _as_amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _clean_tag_hint(raw_hint: Any, category: str) -> str | None:
    if category not in {"structure", "preference"} or not isinstance(raw_hint, str):
        return None
    cleaned = raw_hint.strip()
    for prefix in _TAG_HINT_PREFIXES:
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix):
            cleaned = cleaned[len(prefix) :].strip()
            break
    if 1 <= len(cleaned) <= 12:
        return cleaned[:12]
    return None


def parse_result(
    raw: dict[str, Any],
    candidates: list[dict[str, Any]],
    *,
    source_text: str | None = None,
) -> ExtractionResult:
    """校验模型输出，丢掉不合格条目。宁可少抽，不可错抽。"""
    candidate_ids = {int(item["id"]) for item in candidates if item.get("id") is not None}
    company_ids = {
        int(item["id"])
        for item in candidates
        if item.get("id") is not None and item.get("subject_type") == "company"
    }
    norm_source = denoise.normalize_fact_text(source_text) if source_text else None

    person_id = raw.get("person_id")
    try:
        person_id = int(person_id) if person_id is not None else None
    except (TypeError, ValueError):
        person_id = None
    if person_id is not None and person_id not in candidate_ids:
        # 模型编了个不在候选里的人 → 归属待定
        logger.warning("model returned unknown person_id, dropped")
        person_id = None
    is_company_candidate = person_id is not None and person_id in company_ids

    detected_name = raw.get("detected_name")
    detected_name = str(detected_name).strip()[:50] if detected_name else None
    role = str(raw.get("detected_role") or "").strip().lower()
    raw_persona_tags = raw.get("persona_tags")
    persona_tags = (
        person_service.normalize_persona_tags(
            [str(item) for item in raw_persona_tags if isinstance(item, str | int | float)],
            max_tags=4,
        )
        if isinstance(raw_persona_tags, list)
        else []
    )
    result = ExtractionResult(
        person_id=person_id,
        detected_name=detected_name,
        detected_name_confidence=_as_float(raw.get("detected_name_confidence")) or None,
        # 非法值一律落 customer：模型给别的词不等于换了个角色口径
        detected_role="ge_jie" if role == "ge_jie" else "customer",
        persona_tags=persona_tags,
        is_chat=bool(raw.get("is_chat", True)),
    )

    for item in raw.get("segments") or []:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        speaker = item.get("speaker")
        if not content or speaker not in {"me", "other"}:
            continue
        result.segments.append(
            SegmentDraft(
                speaker=speaker, content=content, said_at=_as_datetime(item.get("said_at"))
            )
        )
    result.segments = result.segments[:MAX_SEGMENTS]

    for item in raw.get("facts") or []:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        category = str(item.get("category") or "").strip()
        if not content or not evidence or category not in FACT_CATEGORIES:
            continue
        if norm_source is not None:
            norm_ev = denoise.normalize_fact_text(evidence)
            if not norm_ev or norm_ev not in norm_source:
                continue
        half_life = item.get("half_life_days")
        if category == "permanent":
            half_life = None
        elif not isinstance(half_life, int) or isinstance(half_life, bool) or half_life <= 0:
            half_life = HALF_LIFE[category]
        layer = str(item.get("layer") or "").strip() or None
        if layer not in FACT_LAYERS:
            layer = None
        if is_company_candidate and layer == "attitude":
            layer = "behavior"
        tag_hint = _clean_tag_hint(item.get("tag_hint"), category)
        raw_scene_role = str(item.get("scene_role") or "").strip() or None
        scene_role = raw_scene_role if raw_scene_role in SCENE_ROLES else None
        ends_at = _as_date(item.get("ends_at"))
        result.facts.append(
            FactDraft(
                content=content,
                category=category,
                confidence=_as_float(item.get("confidence")),
                evidence=evidence,
                half_life_days=half_life,
                layer=layer,
                tag_hint=tag_hint,
                scene_role=scene_role,
                ends_at=ends_at,
            )
        )

    for item in raw.get("events") or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        occurs_on = _as_date(item.get("occurs_on"))
        event_type = str(item.get("type") or "custom").strip()
        evidence = str(item.get("evidence") or "").strip()
        if not title or occurs_on is None or event_type not in EVENT_TYPES or not evidence:
            continue
        lunar = item.get("lunar") if isinstance(item.get("lunar"), dict) else None
        result.events.append(
            EventDraft(
                type=event_type,
                title=title,
                occurs_on=occurs_on,
                confidence=_as_float(item.get("confidence")),
                evidence=evidence,
                lunar=lunar,
            )
        )

    for item in raw.get("ledgers") or []:
        if not isinstance(item, dict):
            continue
        amount = _as_amount(item.get("amount"))
        occurred_at = _as_date(item.get("occurred_at"))
        direction = str(item.get("direction") or "").strip()
        kind = str(item.get("kind") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        if (
            amount is None
            or occurred_at is None
            or direction not in {"in", "out"}
            or kind not in LEDGER_KINDS
            or not evidence
        ):
            continue
        result.ledgers.append(
            LedgerDraft(
                direction=direction,
                kind=kind,
                amount=amount,
                occurred_at=occurred_at,
                confidence=_as_float(item.get("confidence")),
                evidence=evidence,
                note=str(item.get("note") or "").strip() or None,
            )
        )

    return result


async def _candidates(session: AsyncSession) -> list[dict[str, Any]]:
    """最近活跃的 20 个人（核心圈优先，Batch M1）。名单进 prompt，用来判归属。"""
    stmt = (
        select(Person.id, Person.nickname, Person.aliases, Person.subject_type)
        .join(Relationship, Relationship.person_id == Person.id)
        .where(Person.status == "confirmed")
        .order_by(
            case((Relationship.circle == "core", 0), else_=1),
            Relationship.last_interaction_at.desc().nulls_last(),
            Person.id.desc(),
        )
        .limit(20)
    )
    rows = (await session.execute(stmt)).all()
    return [
        {
            "id": row[0],
            "nickname": row[1],
            "aliases": row[2] or [],
            "subject_type": row[3] or "person",
        }
        for row in rows
    ]


async def _clear_previous(session: AsyncSession, raw_input_id: int) -> None:
    """同一张图重复抽取时先清旧结果，保证幂等。

    只清 **pending** 的事实/事件/往来（D-16）：用户已经在确认页点过"对"或"驳回"的条目，
    不能因为一次重抽就被静默删掉。宁可多留一条待确认，也不删已确认的数据。
    """
    await session.execute(delete(ChatSegment).where(ChatSegment.raw_input_id == raw_input_id))
    await session.execute(
        delete(Fact).where(
            Fact.source_type.in_(("screenshot", "text")),
            Fact.source_id == raw_input_id,
            Fact.status == "pending",
        )
    )
    await session.execute(
        delete(Event).where(
            Event.source_type.in_(("screenshot", "text")),
            Event.source_id == raw_input_id,
            Event.status == "pending",
        )
    )
    await session.execute(
        delete(Ledger).where(
            Ledger.source_type.in_(("screenshot", "text")),
            Ledger.source_id == raw_input_id,
            Ledger.status == "pending",
        )
    )


async def _resolve_or_create_person(
    session: AsyncSession,
    user_id: int,
    result: ExtractionResult,
    *,
    auto_confirm: bool = True,
) -> int | None:
    """候选里没命中时，按 `detected_name` 找人；找不到就建人。

    v1.1.0 模块 1：默认 `auto_confirm=True` 直写为 `confirmed`（仍默认落泛客池 `pool`
    避免冲刷核心圈）；传 `auto_confirm=False` 时保留旧 `pending` 行为以兼容回滚。
    """
    name = (result.detected_name or "").strip()
    if not name:
        return None

    found = await person_service.resolve_by_name(session, name)
    if found is not None:
        logger.info("extract merged to existing person person_id=%s", found)
        return found

    pending_id = (
        await session.execute(
            select(Person.id)
            .where(
                Person.status == "pending",
                func.lower(Person.nickname) == name.lower(),
            )
            .order_by(Person.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if pending_id is not None:
        logger.info("extract merged to pending person person_id=%s", pending_id)
        return pending_id

    initial_status = "confirmed" if auto_confirm else "pending"
    summary = await person_service.create_person(
        session,
        user_id,
        nickname=name,
        roles=[result.detected_role],
        status=initial_status,
        detected_name_confidence=result.detected_name_confidence,
        persona_tags=result.persona_tags,
        circle="pool",
    )
    person_id = summary.person.id
    logger.info("extract created %s person person_id=%s", initial_status, person_id)
    return person_id


async def persist_candidates(
    session: AsyncSession,
    *,
    user_id: int,
    raw_input_id: int,
    person_id: int | None,
    result: ExtractionResult,
    source_type: str = "screenshot",
    small_ledger_threshold: Decimal = denoise.DEFAULT_SMALL_LEDGER_THRESHOLD,
    skip_denoise: bool = False,
    auto_confirm: bool = True,
    extraction_log_id: int | None = None,
) -> int | None:
    """把抽取结果落库。v1.1.0 默认 `auto_confirm=True` 直写为 `confirmed` 并立即生效。

    所有自动落库的 facts / events / ledger 均绑定 `extraction_log_id`，
    新增的 `persona_tags` 与明细 ID 记入 `result.applied_summary` 供一键撤销使用。
    """
    await _clear_previous(session, raw_input_id)
    now = datetime.now(UTC)
    target_status = "confirmed" if auto_confirm else "pending"
    created_facts: list[Fact] = []
    created_events: list[Event] = []
    created_ledgers: list[Ledger] = []
    added_persona_tags: list[str] = []

    for index, segment in enumerate(result.segments):
        session.add(
            ChatSegment(
                user_id=user_id,
                raw_input_id=raw_input_id,
                person_id=person_id,
                speaker=segment.speaker,
                content=segment.content,
                said_at=segment.said_at,
                said_at_inferred=segment.said_at is None,
                seq=index,
            )
        )

    if person_id is None:
        person_id = await _resolve_or_create_person(
            session, user_id, result, auto_confirm=auto_confirm
        )
        if person_id is None:
            return None
        await session.execute(
            update(RawInput).where(RawInput.id == raw_input_id).values(person_id=person_id)
        )

    person = await session.get(Person, person_id)
    is_company = person is not None and person.subject_type == "company"

    # 模块 2：无损合并抽取到的人物身份/人群小标签，并记录新增项供批次撤销回滚
    if person is not None and result.persona_tags:
        merged_tags, added_persona_tags = person_service.merge_persona_tags(
            person.persona_tags, result.persona_tags
        )
        if added_persona_tags:
            person.persona_tags = merged_tags
            session.add(person)

    # D-34 B + Batch M2 + v1.2：落库按规范化文本 + 向量余弦(>=0.88) 同义防重压制
    existing_fact_rows = (
        await session.execute(
            select(Fact.id, Fact.status, Fact.category, Fact.content).where(
                Fact.person_id == person_id,
                Fact.status.in_(("pending", "confirmed")),
            )
        )
    ).all()
    existing_contents = [row[3] for row in existing_fact_rows]
    existing_confirmed = [
        (int(row[0]), str(row[2]), str(row[3]))
        for row in existing_fact_rows
        if row[0] is not None and row[1] == "confirmed"
    ]
    suppressed = await denoise.filter_duplicate_facts(
        [fact.content for fact in result.facts], existing_contents
    )

    for fact, is_dup in zip(result.facts, suppressed, strict=True):
        normalized_content = fact.content.strip()
        if not normalized_content or is_dup:
            continue
        resolved_layer = "behavior" if (is_company and fact.layer == "attitude") else fact.layer
        conflict_id = denoise.find_conflicting_fact(
            normalized_content, fact.category, existing_confirmed
        )
        fact_row = Fact(
            user_id=user_id,
            person_id=person_id,
            content=normalized_content,
            category=fact.category,
            half_life_days=fact.half_life_days,
            weight=1.0,
            confidence=fact.confidence,
            source_type=source_type,
            source_id=raw_input_id,
            evidence=fact.evidence,
            status=target_status,
            layer=resolved_layer,
            captured_by="ai_auto" if auto_confirm else "ai_pending",
            captured_at=now if resolved_layer == "attitude" else None,
            tag_hint=fact.tag_hint,
            scene_role=fact.scene_role,
            ends_at=fact.ends_at,
            conflicts_with_fact_id=conflict_id,
            extraction_log_id=extraction_log_id,
            last_confirmed_at=now if auto_confirm else None,
        )
        session.add(fact_row)
        created_facts.append(fact_row)

    # 事件防重：同人 + 同类型 + 同日期（pending/confirmed）不重复写入
    existing_event_keys = {
        (row[0], row[1])
        for row in (
            await session.execute(
                select(Event.type, Event.occurs_on).where(
                    Event.person_id == person_id,
                    Event.status.in_(("pending", "confirmed")),
                )
            )
        ).all()
    }
    for event in result.events:
        ev_key = (event.type, event.occurs_on)
        if ev_key in existing_event_keys:
            continue
        existing_event_keys.add(ev_key)
        ev_row = Event(
            user_id=user_id,
            person_id=person_id,
            type=event.type,
            title=event.title,
            occurs_on=event.occurs_on,
            rrule=default_rrule(event.type),
            lunar=event.lunar,
            source_type=source_type,
            source_id=raw_input_id,
            status=target_status,
            extraction_log_id=extraction_log_id,
            confirmed_at=now if auto_confirm else None,
        )
        session.add(ev_row)
        created_events.append(ev_row)

    # 往来同样按 Batch M2 过滤小额碎账，并按 (direction, amount, occurred_at) 防重
    existing_ledger_keys = {
        (row[0], Decimal(row[1]).quantize(Decimal("0.01")), row[2])
        for row in (
            await session.execute(
                select(Ledger.direction, Ledger.amount, Ledger.occurred_at).where(
                    Ledger.person_id == person_id,
                    Ledger.status.in_(("pending", "confirmed")),
                )
            )
        ).all()
    }
    for ledger in result.ledgers:
        if not skip_denoise and denoise.should_skip_ledger(
            kind=ledger.kind,
            amount=ledger.amount,
            note=ledger.note,
            evidence=ledger.evidence,
            small_ledger_threshold=small_ledger_threshold,
        ):
            continue
        led_key = (ledger.direction, ledger.amount.quantize(Decimal("0.01")), ledger.occurred_at)
        if led_key in existing_ledger_keys:
            continue
        existing_ledger_keys.add(led_key)
        led_row = Ledger(
            user_id=user_id,
            person_id=person_id,
            direction=ledger.direction,
            kind=ledger.kind,
            amount=ledger.amount,
            occurred_at=ledger.occurred_at,
            note=ledger.note,
            source_type=source_type,
            source_id=raw_input_id,
            status=target_status,
            extraction_log_id=extraction_log_id,
            confirmed_at=now if auto_confirm else None,
        )
        session.add(led_row)
        created_ledgers.append(led_row)

    await session.flush()

    superseded_fact_ids: list[int] = []
    if auto_confirm:
        # 延迟导入避免循环依赖
        from app.models.vector import VectorChunk
        from app.services import confirm as confirm_service
        from app.services import ledger as ledger_service
        from app.services import memory_v2

        for fact_row in created_facts:
            conflict_res = await memory_v2.resolve_fact_conflict(
                session, new_fact=fact_row, auto_commit=False
            )
            if conflict_res.superseded_fact_ids:
                superseded_fact_ids.extend(conflict_res.superseded_fact_ids)
        if superseded_fact_ids:
            await session.execute(
                delete(VectorChunk).where(
                    VectorChunk.source_type == "fact",
                    VectorChunk.source_id.in_(superseded_fact_ids),
                )
            )
        for fact_row in created_facts:
            await confirm_service.derive_tags(session, fact_row, user_id)
        if created_ledgers:
            await ledger_service.recalc_totals(session, person_id)
            for led_row in created_ledgers:
                await ledger_service.sync_due_event(session, led_row)

    if person is not None and (created_facts or created_events or added_persona_tags):
        person.summary_stale = True
        session.add(person)

    person_names = {person_id: person.nickname} if person is not None else {}
    written_items = build_written_items(
        created_facts, created_events, created_ledgers, person_names=person_names
    )
    applied_fact_ids = [int(f.id) for f in created_facts if f.id is not None]
    applied_event_ids = [int(e.id) for e in created_events if e.id is not None]
    applied_ledger_ids = [int(item.id) for item in created_ledgers if item.id is not None]
    total_applied = (
        len(applied_fact_ids)
        + len(applied_event_ids)
        + len(applied_ledger_ids)
        + len(added_persona_tags)
    )
    result.extraction_log_id = extraction_log_id
    result.auto_applied_count = total_applied
    result.written_items = written_items
    result.applied_summary = {
        "person_id": person_id,
        "fact_ids": applied_fact_ids,
        "event_ids": applied_event_ids,
        "ledger_ids": applied_ledger_ids,
        "superseded_fact_ids": superseded_fact_ids,
        "added_persona_tags": added_persona_tags,
        "facts_count": len(applied_fact_ids),
        "events_count": len(applied_event_ids),
        "ledgers_count": len(applied_ledger_ids),
        "persona_tags_count": len(added_persona_tags),
        "auto_confirmed": auto_confirm,
        "written_items": written_items,
    }

    # 推进最近联系时间：优先取聊天片段中最晚的 said_at，兜底取材料入库时间，只前进不倒退
    said_times = [
        seg.said_at if seg.said_at.tzinfo is not None else seg.said_at.replace(tzinfo=UTC)
        for seg in result.segments
        if seg.said_at is not None
    ]
    if said_times:
        interaction_at: datetime | None = max(said_times)
    else:
        interaction_at = (
            await session.execute(select(RawInput.created_at).where(RawInput.id == raw_input_id))
        ).scalar_one_or_none()
    await person_service.advance_last_interaction(session, person_id, interaction_at)

    return person_id


async def extract_from_raw_input(
    raw_input_id: int,
    user_id: int,
    forced_person_id: int | None = None,
    *,
    skip_denoise: bool = False,
    prior_context: PriorContext | None = None,
) -> ExtractionResult:
    """编排整个抽取流程。**自己开 session**，绝不复用请求的。

    `user_id` 必须由调用方传进来：raw_inputs 是 RLS 表，**先设变量才能查**，
    否则第一次查询就会因为拿不到 app.user_id 而报错。

    `forced_person_id`：归属待定材料被用户指定了人后重抽时用。设了就把抽取结果
    的归属强制成这个人，不再信模型的归属判断（用户已经拍了板）。

    任何失败都写进 raw_inputs.status='failed'，不向上抛——后台任务没有请求上下文，
    抛出去只会变成一个没人看的堆栈。
    """
    started = time.perf_counter()
    result = ExtractionResult()

    async with scoped_session(user_id) as session:
        # 登记由 db.scoped_session 统一做（D-22）

        raw_input = await session.get(RawInput, raw_input_id)
        if raw_input is None:
            logger.warning("raw_input missing id=%s", raw_input_id)
            return result

        raw_input.status = "processing"
        session.add(raw_input)
        await session.commit()

        try:
            if raw_input.kind == "audio":
                # 批次 5：语音先转写落 raw_text（重试/指派复用已转写文本，不重复扣费）
                if not (raw_input.raw_text or "").strip():
                    audio_bytes = (
                        storage.read_file(raw_input.file_path) if raw_input.file_path else None
                    )
                    if not audio_bytes:
                        raise AppError(
                            ErrorCode.NOT_FOUND, "音频文件已删除，无法转写", status_code=404
                        )
                    filename = (
                        Path(raw_input.file_path).name if raw_input.file_path else "audio.wav"
                    )
                    raw_input.raw_text = await asr.transcribe(audio_bytes, filename=filename)
                    session.add(raw_input)
                    await session.commit()
                prompt_kind = "text"
                image = None
            else:
                prompt_kind = raw_input.kind
                image = (
                    storage.read_file(raw_input.file_path)
                    if (raw_input.kind == "screenshot" and raw_input.file_path)
                    else None
                )

            user_row = await session.get(User, user_id)
            threshold = (
                Decimal(user_row.small_ledger_threshold)
                if user_row is not None and user_row.small_ledger_threshold is not None
                else denoise.DEFAULT_SMALL_LEDGER_THRESHOLD
            )

            # Batch M2 第一级快速降噪：纯文本/语音命中纯水话时直接留档可搜 + 推进联系时间，
            # 不调重型模型、不产生待确认卡片；`skip_denoise=True`（强制重抽）可绕过。
            # 截图必须走 VLM 看图，绝不按空文本拦截。
            if not skip_denoise and raw_input.kind in {"text", "audio"}:
                text_body = (raw_input.raw_text or raw_input.ocr_text or "").strip()
                noisy, noise_reason = (
                    denoise.is_pure_noise(text_body, small_ledger_threshold=threshold)
                    if text_body
                    else (False, None)
                )
                if noisy:
                    resolved_pid = forced_person_id or raw_input.person_id
                    raw_input.person_id = resolved_pid
                    raw_input.status = "done"
                    raw_input.denoise_status = "skipped_noise"
                    raw_input.error_msg = None
                    raw_input.processed_at = datetime.now(UTC)
                    session.add(raw_input)
                    if resolved_pid is not None:
                        max_said = (
                            await session.execute(
                                select(func.max(ChatSegment.said_at)).where(
                                    ChatSegment.raw_input_id == raw_input_id
                                )
                            )
                        ).scalar_one_or_none()
                        await person_service.advance_last_interaction(
                            session, resolved_pid, max_said or raw_input.created_at
                        )
                    await session.commit()
                    logger.info(
                        "extract denoised raw_input_id=%s reason=%s", raw_input_id, noise_reason
                    )
                    try:
                        await rag.index_raw_input(session, raw_input, [])
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "index denoised raw_input failed raw_input_id=%s error=%s",
                            raw_input_id,
                            type(exc).__name__,
                        )
                    return ExtractionResult(person_id=resolved_pid)

            candidates = await _candidates(session)
            prompt = build_prompt(candidates, prompt_kind, prior_context=prior_context)
            reply = await vision.extract(
                prompt=prompt,
                image=image,
                text=raw_input.raw_text or raw_input.ocr_text,
                schema={"type": "object"},
            )
            result = parse_result(
                reply.parsed,
                candidates,
                source_text=raw_input.raw_text or raw_input.ocr_text,
            )
            if forced_person_id is not None:
                result.person_id = forced_person_id

            # v1.1.0 模块 1：先建 ExtractionLog 拿 id，再直写记录以支撑整批撤销
            ext_log = ExtractionLog(
                user_id=user_id,
                raw_input_id=raw_input_id,
                model_name=reply.model,
                prompt_version=PROMPT_VERSION,
                raw_output={"content": reply.raw[:4000]},
                confidence_avg=_avg_confidence(result),
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            session.add(ext_log)
            await session.flush()

            source_type = "text" if raw_input.kind in {"text", "audio"} else "screenshot"
            resolved_person_id = await persist_candidates(
                session,
                user_id=user_id,
                raw_input_id=raw_input_id,
                person_id=result.person_id,
                result=result,
                source_type=source_type,
                small_ledger_threshold=threshold,
                skip_denoise=skip_denoise,
                auto_confirm=True,
                extraction_log_id=ext_log.id,
            )

            await session.flush()
            applied_count = int(result.auto_applied_count or 0)
            result.person_id = resolved_person_id
            result.extraction_log_id = ext_log.id
            raw_input.person_id = resolved_person_id
            raw_input.status = "done"
            raw_input.denoise_status = "extracted" if applied_count > 0 else "extracted_empty"
            raw_input.error_msg = None
            raw_input.processed_at = datetime.now(UTC)
            session.add(raw_input)

            ext_log.parsed_output = {
                "person_id": result.person_id,
                "facts": len(result.facts),
                "events": len(result.events),
                "ledgers": len(result.ledgers),
                "segments": len(result.segments),
                "auto_applied_count": applied_count,
                **result.applied_summary,
            }
            ext_log.latency_ms = int((time.perf_counter() - started) * 1000)
            session.add(ext_log)
            await session.commit()
            logger.info(
                "extract done raw_input_id=%s log_id=%s applied=%s provider=%s",
                raw_input_id,
                ext_log.id,
                applied_count,
                reply.provider,
            )

            # B-02：用户关掉「保留原图」时，识别完删图前先落 ocr_text 兜底；
            await _drop_image_if_disabled(session, raw_input, user_id, result.segments)

            # 把这次投喂的原文及直写 confirmed 的事实进检索索引
            try:
                await rag.index_raw_input(session, raw_input, result.segments)
                applied_fact_ids = list(result.applied_summary.get("fact_ids") or [])
                if applied_fact_ids:
                    await rag.schedule_index_facts_batch(user_id, applied_fact_ids)
            except Exception as exc:  # noqa: BLE001 - 索引失败不许拖垮投喂
                logger.warning(
                    "index raw_input failed raw_input_id=%s error=%s",
                    raw_input_id,
                    type(exc).__name__,
                )
            if resolved_person_id is not None and applied_count > 0:
                from app.services import preference_inference as pref_service
                from app.services import profile as profile_service

                await profile_service.schedule_summary_refresh(user_id, resolved_person_id)
                if any(f.category == "preference" for f in result.facts):
                    await pref_service.schedule_preference_refresh(user_id, resolved_person_id)
        except AppError as exc:
            await session.rollback()
            await _mark_failed(session, raw_input_id, user_id, exc.code.value, started)
        except Exception as exc:  # noqa: BLE001 — 后台任务不能把异常抛出去
            await session.rollback()
            # 隐私红线（§14.3）：只记异常类名，不打 traceback（可能含 SQL 参数与原文）
            logger.error(
                "extract crashed raw_input_id=%s error=%s", raw_input_id, type(exc).__name__
            )
            await _mark_failed(session, raw_input_id, user_id, type(exc).__name__, started)

    return result


async def _drop_image_if_disabled(
    session: AsyncSession,
    raw_input: RawInput,
    user_id: int,
    segments: Sequence[Any] | None = None,
) -> None:
    """用户关掉「保留原图」时，识别完把文件删掉（B-02：删前落 ocr_text 兜底）。

    删原图前若 `ocr_text` 为空，把已识别对话片段拼接写入 `ocr_text`，
    这样既信守隐私立即删磁盘原图，又保证归属待定后续指派重抽与 RAG 检索绝不丢原文。
    """
    user = await session.get(User, user_id)
    if user is None or user.keep_original_images:
        return
    if not raw_input.file_path:
        return

    if not (raw_input.ocr_text or "").strip():
        stitched = await rag.raw_input_content(session, raw_input, segments)
        if stitched:
            raw_input.ocr_text = stitched[:8000]
            session.add(raw_input)

    if storage.delete_file(raw_input.file_path, person_id=raw_input.person_id):
        raw_input.file_path = None
        raw_input.file_deleted_at = datetime.now(UTC)
        session.add(raw_input)
        await session.commit()


def _avg_confidence(result: ExtractionResult) -> float:
    scores = [item.confidence for item in result.facts]
    if not scores:
        return 0.0
    return round(sum(scores) / len(scores), 3)


async def _mark_failed(
    session: AsyncSession,
    raw_input_id: int,
    user_id: int,
    reason: str,
    started: float,
) -> None:
    """失败也要留痕：raw_inputs 标 failed，审计表照样写一条。"""
    raw_input = await session.get(RawInput, raw_input_id)
    if raw_input is not None:
        raw_input.status = "failed"
        raw_input.error_msg = reason[:500]
        raw_input.processed_at = datetime.now(UTC)
        session.add(raw_input)

    session.add(
        ExtractionLog(
            user_id=user_id,
            raw_input_id=raw_input_id,
            model_name=None,
            prompt_version=PROMPT_VERSION,
            parsed_output={"error": reason},
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    )
    await session.commit()
