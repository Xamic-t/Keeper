"""确认队列：AI 抽出来的东西，人点一遍 ✓ / ✗ 才进档案。

对应文档：specs/05-confirm.md

三条规则：
  ① AI 不许直接写档案（生日、金额、禁忌抽错比没有系统更糟）
  ② 每张卡片必须带出处（evidence + 原图 URL）
  ③ 确认后要级联：派生标签 → 重算累计 → 标记综述过期
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import ledger as ledger_service
from app.services import preference_inference as pref_service
from app.services import profile as profile_service
from app.services import rag

logger = logging.getLogger(__name__)

# 事实类别 → 标签 key（tags 表的 CHECK 白名单只有这 6 个）
# v3.8（docs/50 C1/C2）：只从 structure / preference 派生。
# situation（半衰期 60 天）/ mood（14 天）是**状态**不是共性，
# 升格成标签会让「最近睡得晚」挂到人列表上误导用户——用户原话是
# 「标签应该是共性，不是短期状态」。
CATEGORY_TO_KEY = {
    "structure": "industry",
    "preference": "preference",
}

# 这些前缀在派生标签时剥掉，剩下的才像"标签值"
_VALUE_PREFIXES = ("喜欢", "爱喝", "爱吃", "爱", "常喝", "偏好", "从事", "做的", "做", "在")

MAX_TAG_LENGTH = 100


@dataclass(slots=True)
class ConfirmResult:
    fact_id: int
    status: str
    cascaded: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class BatchResult:
    confirmed: int = 0
    skipped: int = 0
    skipped_ids: list[int] = field(default_factory=list)


@dataclass(slots=True)
class ConfirmationItem:
    id: int
    content: str
    category: str
    confidence: float
    evidence: str | None
    raw_input_id: int | None
    created_at: datetime
    # fact = 已归属的事实卡片；unassigned = 归属待定的材料（id 是 raw_input.id）
    # event / ledger = D-16 新增：抽取出来待确认的事件与往来（id 是各自表的 id）
    kind: str = "fact"
    # 事件 / 往来的结构化细节（occurs_on、amount、direction…），前端直接渲染
    extra: dict[str, Any] | None = None
    # 事实分层（meta / behavior / attitude），仅 kind=='fact' 有值
    layer: str | None = None
    # 是否存在可展示原图（仅 screenshot 为 True，避免 text/audio 拼出失效 thumb_url）
    has_image: bool = False
    # v1.2：与同人同类别旧已确认事实冲突提示
    conflicts_with_fact_id: int | None = None
    conflicts_with_content: str | None = None


@dataclass(slots=True)
class ConfirmationGroup:
    person_id: int | None
    nickname: str
    items: list[ConfirmationItem]
    # confirmed / pending / None（归属待定）；pending 人的档案页会 404，前端据此隐藏「看档案」
    person_status: str | None = None
    # core / pool / None（Batch M1：核心圈分组优先于泛客池）
    person_circle: str | None = None


def _tag_value(content: str) -> str | None:
    """从事实内容里抠出一个短标签值。规则版，抽不出就返回 None。"""
    text = content.strip()
    for prefix in _VALUE_PREFIXES:
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix) :]
            break
    for separator in ("，", ",", "。", "；", ";", "、"):
        text = text.split(separator)[0]
    text = text.strip()
    if not text or len(text) < 2:
        return None
    return text[:MAX_TAG_LENGTH]


def _build_derived_tag_row(fact: Fact, user_id: int) -> dict[str, Any] | None:
    """计算单条事实派生的标签字典；不需派生或抽不出值返回 None。"""
    key = CATEGORY_TO_KEY.get(fact.category)
    if key is None:
        # permanent / taboo / situation / mood 不建标签：
        # 生日进关系表，禁忌单独存，短期状态与情绪不值得沉淀
        return None

    hint = (getattr(fact, "tag_hint", None) or "").strip()
    value = hint[:MAX_TAG_LENGTH] if len(hint) >= 1 else _tag_value(fact.content)
    if value is None:
        return None

    # structure 里提到家属的，归到 family 而不是 industry
    if key == "industry" and any(
        word in fact.content for word in ("女儿", "儿子", "孩子", "老公", "老婆", "爸", "妈")
    ):
        key = "family"

    # 剩下的两类半衰期都够长（structure 365 / preference 180），不需要过期时间
    return {
        "user_id": user_id,
        "person_id": fact.person_id,
        "key": key,
        "value": value,
        "source_fact_id": fact.id,
        "expires_at": None,
        "confidence": fact.confidence,
    }


async def derive_tags(session: AsyncSession, fact: Fact, user_id: int) -> int:
    """按事实的 category 派生标签。重复的忽略，抽不出值就跳过。"""
    row = _build_derived_tag_row(fact, user_id)
    if row is None:
        return 0

    await session.execute(
        insert(Tag)
        .values(**row)
        .on_conflict_do_nothing(index_elements=["person_id", "key", "value"])
    )
    return 1


_ALLOWED_SNAPSHOT_KEYS = frozenset(
    {
        "status",
        "category",
        "layer",
        "scene_role",
        "ends_at",
        "weight",
        "type",
        "occurs_on",
        "direction",
        "kind",
        "amount",
        "occurred_at",
        "due_date",
        "settled_at",
        "changed_fields",
        "tag_count",
        "facts_count",
        "events_count",
        "ledgers_count",
        "persona_tags_removed",
    }
)


def sanitize_edit_snapshot(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """脱敏回写快照：仅保留结构化枚举/计数/变更字段名，绝不落原文、证据或人名。"""
    if not data:
        return None
    sanitized: dict[str, Any] = {}
    for key, val in data.items():
        if key not in _ALLOWED_SNAPSHOT_KEYS:
            continue
        if isinstance(val, date | datetime):
            sanitized[key] = val.isoformat()
        elif isinstance(val, Decimal):
            sanitized[key] = str(val)
        else:
            sanitized[key] = val
    return sanitized or None


def append_user_edit_event(
    log_row: ExtractionLog,
    action: str,
    *,
    entity_type: str,
    entity_id: int | None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    category: str | None = None,
    count_delta: int = 1,
) -> dict[str, Any]:
    """向 `extraction_logs.user_edits` 追加脱敏撤销/编辑审计事件（v1.1.0 模块 1）。"""
    log_row.user_action = action
    prev = dict(log_row.user_edits) if isinstance(log_row.user_edits, dict) else {}

    delta = max(1, count_delta)
    counts = dict(prev.get("counts") or {})
    counts[action] = int(counts.get(action, 0)) + delta
    prev["counts"] = counts

    if category:
        by_cat = dict(prev.get("by_category") or {})
        cat_bucket = dict(by_cat.get(category) or {})
        cat_bucket[action] = int(cat_bucket.get(action, 0)) + delta
        by_cat[category] = cat_bucket
        prev["by_category"] = by_cat

    before_clean = sanitize_edit_snapshot(before)
    after_clean = sanitize_edit_snapshot(after)
    if before_clean and after_clean and before_clean.get("category") != after_clean.get("category"):
        if before_clean.get("category") and after_clean.get("category"):
            cat_diffs = list(prev.get("category_diffs") or [])
            cat_diffs.append({"from": before_clean["category"], "to": after_clean["category"]})
            prev["category_diffs"] = cat_diffs[-30:]
    if before_clean and after_clean and before_clean.get("layer") != after_clean.get("layer"):
        if "layer" in before_clean or "layer" in after_clean:
            layer_diffs = list(prev.get("layer_diffs") or [])
            layer_diffs.append({"from": before_clean.get("layer"), "to": after_clean.get("layer")})
            prev["layer_diffs"] = layer_diffs[-30:]

    event_item: dict[str, Any] = {
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "before": before_clean,
        "after": after_clean,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    events_list = list(prev.get("events") or [])
    events_list.append(event_item)
    prev["events"] = events_list[-50:]

    if entity_type == "batch" and action == "revoke":
        batches = list(prev.get("revoked_batches") or [])
        batches.append({"timestamp": event_item["timestamp"], "summary": after_clean})
        prev["revoked_batches"] = batches[-10:]

    log_row.user_edits = prev
    return prev


async def _find_extraction_log(
    session: AsyncSession,
    *,
    extraction_log_id: int | None = None,
    raw_input_id: int | None = None,
) -> ExtractionLog | None:
    if extraction_log_id is not None:
        log_row = await session.get(ExtractionLog, extraction_log_id)
        if log_row is not None:
            return log_row
    if raw_input_id is not None:
        return (
            await session.execute(
                select(ExtractionLog)
                .where(ExtractionLog.raw_input_id == raw_input_id)
                .order_by(ExtractionLog.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    return None


async def record_entity_edit_feedback(
    session: AsyncSession,
    *,
    extraction_log_id: int | None,
    raw_input_id: int | None,
    action: str,
    entity_type: str,
    entity_id: int | None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    category: str | None = None,
    count_delta: int = 1,
) -> None:
    """按 extraction_log_id（优先）或 raw_input_id 回写脱敏纠偏/撤销记录。"""
    log_row = await _find_extraction_log(
        session, extraction_log_id=extraction_log_id, raw_input_id=raw_input_id
    )
    if log_row is None:
        return
    append_user_edit_event(
        log_row,
        action,
        entity_type=entity_type,
        entity_id=entity_id,
        before=before,
        after=after,
        category=category,
        count_delta=count_delta,
    )
    session.add(log_row)


async def record_extraction_feedback(
    session: AsyncSession,
    raw_input_id: int | None,
    action: str,
    *,
    edits: dict[str, Any] | None = None,
    category: str | None = None,
    category_diff: tuple[str, str] | None = None,
    layer_diff: tuple[str | None, str | None] | None = None,
    count_delta: int = 1,
) -> None:
    """回写最新一条 extraction_logs 的脱敏用户反馈（confirmed/rejected/edited）。

    严格零隐私：只记录动作计数、分类/层级变更枚举与字段名，绝不写原文、证据或人名。
    """
    if not raw_input_id:
        return
    log_row = (
        await session.execute(
            select(ExtractionLog)
            .where(ExtractionLog.raw_input_id == raw_input_id)
            .order_by(ExtractionLog.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if log_row is None:
        return
    log_row.user_action = action
    prev = dict(log_row.user_edits) if isinstance(log_row.user_edits, dict) else {}

    counts = dict(prev.get("counts") or {})
    counts[action] = int(counts.get(action, 0)) + max(1, count_delta)
    prev["counts"] = counts

    if category:
        by_cat = dict(prev.get("by_category") or {})
        cat_bucket = dict(by_cat.get(category) or {})
        cat_bucket[action] = int(cat_bucket.get(action, 0)) + max(1, count_delta)
        by_cat[category] = cat_bucket
        prev["by_category"] = by_cat

    if category_diff and category_diff[0] != category_diff[1]:
        cat_diffs = list(prev.get("category_diffs") or [])
        cat_diffs.append({"from": category_diff[0], "to": category_diff[1]})
        prev["category_diffs"] = cat_diffs[-20:]

    if layer_diff and layer_diff[0] != layer_diff[1]:
        layer_diffs = list(prev.get("layer_diffs") or [])
        layer_diffs.append({"from": layer_diff[0], "to": layer_diff[1]})
        prev["layer_diffs"] = layer_diffs[-20:]

    if edits:
        events_list = list(prev.get("events", []))
        events_list.append(edits)
        prev["events"] = events_list[-30:]

    log_row.user_edits = prev
    session.add(log_row)


async def confirm_fact(
    session: AsyncSession,
    fact_id: int,
    user_id: int,
    *,
    replace_conflict: bool = False,
) -> ConfirmResult:
    """确认一条事实并触发级联。已确认过的再点一次报 400，防止误点。

    `replace_conflict=True` 且存在同人已确认冲突旧事实时，原子把旧事实置为 `rejected`
    并清理其 `vector_chunks`、重算派生标签，避免新旧冲突事实并存档案。
    """
    fact = await session.get(Fact, fact_id)
    if fact is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)
    if fact.status != "pending":
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这条已经处理过了",
            status_code=400,
            detail={"status": fact.status},
        )

    fact.status = "confirmed"
    fact.last_confirmed_at = datetime.now(UTC)
    session.add(fact)

    replaced_fact_id: int | None = None
    if replace_conflict and fact.conflicts_with_fact_id is not None:
        old_fact = await session.get(Fact, fact.conflicts_with_fact_id)
        if (
            old_fact is not None
            and old_fact.id != fact.id
            and old_fact.person_id == fact.person_id
            and old_fact.status == "confirmed"
        ):
            old_fact.status = "rejected"
            session.add(old_fact)
            await session.execute(
                delete(VectorChunk).where(
                    VectorChunk.source_type == "fact",
                    VectorChunk.source_id == old_fact.id,
                )
            )
            replaced_fact_id = old_fact.id

    await session.flush()
    if replaced_fact_id is not None:
        tags_derived = await profile_service.rebuild_tags(
            session, person_id=fact.person_id, user_id=user_id
        )
    else:
        tags_derived = await derive_tags(session, fact, user_id)

    # 涉及金额的事实（极少见）顺手重算一次累计，保证 total_* 不会落后
    totals_recalculated = False
    if fact.category == "permanent" and "元" in fact.content:
        await ledger_service.recalc_totals(session, fact.person_id)
        totals_recalculated = True

    person = await session.get(Person, fact.person_id)
    summary_stale = False
    if person is not None:
        person.summary_stale = True
        session.add(person)
        summary_stale = True

    if fact.source_type in ("screenshot", "text") and fact.source_id is not None:
        await record_extraction_feedback(
            session,
            fact.source_id,
            "confirmed",
            category=fact.category,
            edits={"fact_id": fact_id, "action": "confirmed", "category": fact.category},
        )

    await session.commit()

    # 确认过的事实才进检索索引（待确认的是猜测，让它被检索到等于让模型编）。
    # 索引失败不影响确认结果：RAG 是增强，不是主流程（§19.7.3 第三条）。
    try:
        await rag.index_fact(session, fact)
    except Exception as exc:  # noqa: BLE001 - 索引失败不许拖垮确认
        logger.warning("index fact failed fact_id=%s error=%s", fact_id, type(exc).__name__)

    # D2（docs/50）：确认事实后异步重写综述，不再等用户手动点「重写」
    await profile_service.schedule_summary_refresh(user_id, fact.person_id)
    if fact.category == "preference":
        await pref_service.schedule_preference_refresh(user_id, fact.person_id)

    return ConfirmResult(
        fact_id=fact_id,
        status="confirmed",
        cascaded={
            "tags_derived": tags_derived,
            "totals_recalculated": totals_recalculated,
            "summary_stale": summary_stale,
            "replaced_fact_id": replaced_fact_id,
        },
    )


async def reject_fact(session: AsyncSession, fact_id: int) -> ConfirmResult:
    """驳回一条。数据保留（用来改进抽取），但档案页不展示。"""
    fact = await session.get(Fact, fact_id)
    if fact is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)
    if fact.status != "pending":
        raise AppError(ErrorCode.INVALID_STATE, "这条已经处理过了", status_code=400)

    fact.status = "rejected"
    session.add(fact)
    if fact.source_type in ("screenshot", "text") and fact.source_id is not None:
        await record_extraction_feedback(
            session,
            fact.source_id,
            "rejected",
            category=fact.category,
            edits={"fact_id": fact_id, "action": "rejected", "category": fact.category},
        )
    await session.commit()
    return ConfirmResult(fact_id=fact_id, status="rejected", cascaded={})


async def reassign_fact(
    session: AsyncSession,
    fact_id: int,
    user_id: int,
    *,
    person_id: int | None = None,
    content: str | None = None,
    category: str | None = None,
    layer: str | None = None,
) -> ConfirmResult:
    """改归属 / 改内容 / 改分类或层级后确认。改归属要重新派生标签。"""
    fact = await session.get(Fact, fact_id)
    if fact is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)

    original_person_id = fact.person_id
    original_category = fact.category
    original_layer = fact.layer
    changed_fields: list[str] = []
    if person_id is not None:
        if await session.get(Person, person_id) is None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
        if person_id != fact.person_id:
            changed_fields.append("person_id")
        fact.person_id = person_id
    if content is not None:
        if content != fact.content:
            changed_fields.append("content")
        fact.content = content
    if category is not None:
        if category != fact.category:
            changed_fields.append("category")
        fact.category = category
    if layer is not None:
        if layer != fact.layer:
            changed_fields.append("layer")
        fact.layer = layer

    fact.status = "confirmed"
    fact.last_confirmed_at = datetime.now(UTC)
    session.add(fact)

    tags_derived = await derive_tags(session, fact, user_id)
    person = await session.get(Person, fact.person_id)
    if person is not None:
        person.summary_stale = True
        session.add(person)

    # D-32 A：改了归属就必须重算两个人的标签——原主人那边会留下过期标签。
    if person_id is not None and person_id != original_person_id:
        await profile_service.rebuild_tags(session, person_id=person_id, user_id=user_id)
        await profile_service.rebuild_tags(
            session, person_id=original_person_id, user_id=user_id
        )

    if fact.source_type in ("screenshot", "text") and fact.source_id is not None:
        cat_diff = (
            (original_category, fact.category) if fact.category != original_category else None
        )
        lay_diff = (original_layer, fact.layer) if fact.layer != original_layer else None
        edit_payload: dict[str, Any] = {
            "fact_id": fact_id,
            "action": "edited" if changed_fields else "confirmed",
            "category": fact.category,
            "changed_fields": changed_fields,
        }
        if cat_diff:
            edit_payload["from_category"] = cat_diff[0]
            edit_payload["to_category"] = cat_diff[1]
        if lay_diff:
            edit_payload["from_layer"] = lay_diff[0]
            edit_payload["to_layer"] = lay_diff[1]
        await record_extraction_feedback(
            session,
            fact.source_id,
            "edited" if changed_fields else "confirmed",
            category=fact.category,
            category_diff=cat_diff,
            layer_diff=lay_diff,
            edits=edit_payload if changed_fields else None,
        )

    await session.commit()

    # 改归属 / 改内容后确认的事实也要同步进检索切片并触发综述刷新（批次 3）
    try:
        await rag.index_fact(session, fact)
    except Exception as exc:  # noqa: BLE001 - 索引失败不许拖垮改归属确认
        logger.warning(
            "index reassigned fact failed fact_id=%s error=%s", fact_id, type(exc).__name__
        )
    await profile_service.schedule_summary_refresh(user_id, fact.person_id)
    if fact.category == "preference":
        await pref_service.schedule_preference_refresh(user_id, fact.person_id)

    return ConfirmResult(
        fact_id=fact_id,
        status="confirmed",
        cascaded={
            "tags_derived": tags_derived,
            "totals_recalculated": False,
            "summary_stale": True,
        },
    )


async def confirm_event(
    session: AsyncSession,
    event_id: int,
    *,
    occurs_on: date | None = None,
    title: str | None = None,
) -> ConfirmResult:
    """确认一条抽取出来的事件（D-16），支持确认前行内微调日期/标题。

    确认前它只是 AI 的猜测：reminder / 日历 / 今日都不会看到它。
    确认后立刻生效，下一轮定时任务就会按它生成提醒。
    """
    event = await session.get(Event, event_id)
    if event is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)
    if event.status != "pending":
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这条已经处理过了",
            status_code=400,
            detail={"status": event.status},
        )

    if occurs_on is not None:
        event.occurs_on = occurs_on
    if title is not None and title.strip():
        event.title = title.strip()
    event.status = "confirmed"
    event.confirmed_at = datetime.now(UTC)
    session.add(event)

    if event.person_id is not None:
        person = await session.get(Person, event.person_id)
        if person is not None:
            person.summary_stale = True
            session.add(person)

    await session.commit()
    return ConfirmResult(
        fact_id=event_id,
        status="confirmed",
        cascaded={"kind": "event", "summary_stale": event.person_id is not None},
    )


async def reject_event(session: AsyncSession, event_id: int) -> ConfirmResult:
    """驳回一条事件。数据保留（用于改进抽取），但不再参与任何提醒与日历。"""
    event = await session.get(Event, event_id)
    if event is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)
    if event.status != "pending":
        raise AppError(ErrorCode.INVALID_STATE, "这条已经处理过了", status_code=400)

    event.status = "rejected"
    session.add(event)
    await session.commit()
    return ConfirmResult(fact_id=event_id, status="rejected", cascaded={"kind": "event"})


async def confirm_ledger(
    session: AsyncSession,
    ledger_id: int,
    *,
    amount: Decimal | None = None,
    note: str | None = None,
) -> ConfirmResult:
    """确认一笔往来（D-16），支持确认前行内微调金额/备注。级联：重算累计 + 同步结款事件。"""
    entry = await session.get(Ledger, ledger_id)
    if entry is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)
    if entry.status != "pending":
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这条已经处理过了",
            status_code=400,
            detail={"status": entry.status},
        )

    if amount is not None:
        entry.amount = amount
    if note is not None:
        entry.note = note.strip() or None
    entry.status = "confirmed"
    entry.confirmed_at = datetime.now(UTC)
    session.add(entry)

    await ledger_service.recalc_totals(session, entry.person_id)
    await ledger_service.sync_due_event(session, entry)

    person = await session.get(Person, entry.person_id)
    if person is not None:
        person.summary_stale = True
        session.add(person)

    await session.commit()
    return ConfirmResult(
        fact_id=ledger_id,
        status="confirmed",
        cascaded={"kind": "ledger", "totals_recalculated": True, "summary_stale": True},
    )


async def reject_ledger(session: AsyncSession, ledger_id: int) -> ConfirmResult:
    """驳回一笔往来。派生的结款事件同步变成 rejected（所有查询都只认 confirmed）。"""
    entry = await session.get(Ledger, ledger_id)
    if entry is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待确认", status_code=404)
    if entry.status != "pending":
        raise AppError(ErrorCode.INVALID_STATE, "这条已经处理过了", status_code=400)

    entry.status = "rejected"
    session.add(entry)

    await ledger_service.recalc_totals(session, entry.person_id)
    await ledger_service.sync_due_event(session, entry)

    await session.commit()
    return ConfirmResult(fact_id=ledger_id, status="rejected", cascaded={"kind": "ledger"})


async def confirm_person(
    session: AsyncSession, person_id: int, *, circle: str | None = None
) -> ConfirmResult:
    """确认一个 AI 抽出来的新人（D-11）：pending → confirmed，从此进档案。"""
    if circle is not None and circle not in ("core", "pool"):
        raise AppError(ErrorCode.VALIDATION_ERROR, "圈层只能是 core 或 pool", status_code=400)
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个待确认的人", status_code=404)
    if person.status != "pending":
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这个人已经处理过了",
            status_code=400,
            detail={"status": person.status},
        )

    person.status = "confirmed"
    session.add(person)
    final_circle = circle
    if circle is not None:
        rel = (
            await session.execute(select(Relationship).where(Relationship.person_id == person_id))
        ).scalar_one_or_none()
        if rel is not None:
            rel.circle = circle
            session.add(rel)
    await session.commit()
    cascaded: dict[str, Any] = {"kind": "new_person"}
    if final_circle is not None:
        cascaded["circle"] = final_circle
    return ConfirmResult(fact_id=person_id, status="confirmed", cascaded=cascaded)


async def reject_person(session: AsyncSession, person_id: int) -> ConfirmResult:
    """驳回新人：**删掉这个人**，挂在它名下的 pending 事实 / 事件 / 往来随之级联删除。

    为什么删而不是留个 rejected：pending 人本来就是「还没进档案的壳」，
    留着会让列表 / 助理找人到处要过滤；原文仍在 `extraction_logs` 与
    `raw_inputs` 里，排障与改进抽取都不受影响。
    """
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个待确认的人", status_code=404)
    if person.status != "pending":
        raise AppError(ErrorCode.INVALID_STATE, "这个人已经处理过了", status_code=400)

    await session.delete(person)
    await session.commit()
    return ConfirmResult(fact_id=person_id, status="rejected", cascaded={"kind": "new_person"})


async def merge_pending_person(
    session: AsyncSession,
    pending_person_id: int,
    target_person_id: int,
) -> ConfirmResult:
    """将 AI 识别的待确认新人合并到已有联系人（specs/05-confirm.md）。

    迁移全部关联材料/片段/事实/事件/往来/检索切片至目标联系人，
    追加源昵称为目标别名，删掉 pending 壳；待确认事实保持 pending，不绕过人工确认闸门。
    """
    if pending_person_id == target_person_id:
        raise AppError(ErrorCode.INVALID_STATE, "不能把同一个人合并给自己", status_code=400)

    pending = await session.get(Person, pending_person_id)
    if pending is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个待确认的人", status_code=404)
    if pending.status != "pending":
        raise AppError(ErrorCode.INVALID_STATE, "这个人已经处理过了", status_code=400)

    target = await session.get(Person, target_person_id)
    if target is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到目标联系人", status_code=404)
    if target.status != "confirmed":
        raise AppError(ErrorCode.INVALID_STATE, "只能合并到已确认的联系人", status_code=400)

    moved_raw = (
        await session.execute(
            update(RawInput)
            .where(RawInput.person_id == pending_person_id)
            .values(person_id=target_person_id)
        )
    ).rowcount or 0
    await session.execute(
        update(ChatSegment)
        .where(ChatSegment.person_id == pending_person_id)
        .values(person_id=target_person_id)
    )
    moved_facts = (
        await session.execute(
            update(Fact)
            .where(Fact.person_id == pending_person_id)
            .values(person_id=target_person_id)
        )
    ).rowcount or 0
    moved_events = (
        await session.execute(
            update(Event)
            .where(Event.person_id == pending_person_id)
            .values(person_id=target_person_id)
        )
    ).rowcount or 0
    moved_ledgers = (
        await session.execute(
            update(Ledger)
            .where(Ledger.person_id == pending_person_id)
            .values(person_id=target_person_id)
        )
    ).rowcount or 0
    await session.execute(
        update(VectorChunk)
        .where(VectorChunk.person_id == pending_person_id)
        .values(person_id=target_person_id)
    )

    existing_aliases = [str(a).strip() for a in (target.aliases or []) if str(a).strip()]
    candidates = [pending.nickname, *(pending.aliases or [])]
    alias_added: list[str] = []
    for raw_name in candidates:
        name = str(raw_name or "").strip()
        if not name or name == target.nickname or name in existing_aliases:
            continue
        existing_aliases.append(name)
        alias_added.append(name)

    target.aliases = existing_aliases
    target.summary_stale = True
    session.add(target)
    await session.flush()

    await session.delete(pending)
    await session.flush()
    await ledger_service.recalc_totals(session, target_person_id)
    await session.commit()

    return ConfirmResult(
        fact_id=target_person_id,
        status="merged",
        cascaded={
            "kind": "new_person_merge",
            "merged_from": pending_person_id,
            "target_person_id": target_person_id,
            "moved_raw_inputs": moved_raw,
            "moved_facts": moved_facts,
            "moved_events": moved_events,
            "moved_ledgers": moved_ledgers,
            "alias_added": alias_added,
        },
    )


async def batch_confirm(session: AsyncSession, fact_ids: list[int], user_id: int) -> BatchResult:
    """批量确认（单事务批量落库 + 后台分批向量化 + 去重人异步刷新）。

    某条不存在、非 pending 或重复提交均跳过，不整体失败；
    200 条确认从串行 ~110s 压到 < 0.5s。
    """
    result = BatchResult()
    if not fact_ids:
        return result

    unique_requested = list(dict.fromkeys(fact_ids))
    rows = list(
        (await session.execute(select(Fact).where(Fact.id.in_(unique_requested)))).scalars().all()
    )
    fact_map = {fact.id: fact for fact in rows if fact.id is not None}

    to_confirm: list[Fact] = []
    seen_confirmed: set[int] = set()
    for fid in fact_ids:
        fact = fact_map.get(fid)
        if fact is None:
            logger.warning(
                "batch confirm skipped fact_id=%s code=%s", fid, ErrorCode.NOT_FOUND.value
            )
            result.skipped += 1
            result.skipped_ids.append(fid)
            continue
        if fact.status != "pending" or fid in seen_confirmed:
            logger.warning(
                "batch confirm skipped fact_id=%s code=%s", fid, ErrorCode.INVALID_STATE.value
            )
            result.skipped += 1
            result.skipped_ids.append(fid)
            continue
        seen_confirmed.add(fid)
        to_confirm.append(fact)

    if not to_confirm:
        return result

    confirmed_ids = [int(fact.id) for fact in to_confirm if fact.id is not None]
    person_ids = sorted({fact.person_id for fact in to_confirm})
    money_person_ids = sorted(
        {
            fact.person_id
            for fact in to_confirm
            if fact.category == "permanent" and "元" in fact.content
        }
    )
    pref_person_ids = sorted(
        {fact.person_id for fact in to_confirm if fact.category == "preference"}
    )

    now = datetime.now(UTC)
    try:
        await session.execute(
            update(Fact)
            .where(Fact.id.in_(confirmed_ids))
            .values(status="confirmed", last_confirmed_at=now)
        )

        # 批量派生标签并按唯一键去重，一次 INSERT ON CONFLICT DO NOTHING
        dedup_tags: dict[tuple[int, str, str], dict[str, Any]] = {}
        for fact in to_confirm:
            tag_row = _build_derived_tag_row(fact, user_id)
            if tag_row is not None:
                dedup_tags[(tag_row["person_id"], tag_row["key"], tag_row["value"])] = tag_row
        if dedup_tags:
            await session.execute(
                insert(Tag)
                .values(list(dedup_tags.values()))
                .on_conflict_do_nothing(index_elements=["person_id", "key", "value"])
            )

        for pid in money_person_ids:
            await ledger_service.recalc_totals(session, pid)

        if person_ids:
            await session.execute(
                update(Person).where(Person.id.in_(person_ids)).values(summary_stale=True)
            )

        source_counts: dict[tuple[int, str], int] = {}
        for fact in to_confirm:
            if fact.source_type in ("screenshot", "text") and fact.source_id is not None:
                key = (fact.source_id, fact.category)
                source_counts[key] = source_counts.get(key, 0) + 1
        for (sid, cat), cnt in sorted(source_counts.items()):
            await record_extraction_feedback(
                session, sid, "confirmed", category=cat, count_delta=cnt
            )

        await session.commit()
    except Exception:
        await session.rollback()
        raise

    result.confirmed = len(confirmed_ids)

    # 后台按每批 20 条向量化 + 按去重 person_id 各触发一次综述/偏好刷新
    await rag.schedule_index_facts_batch(user_id, confirmed_ids)
    for pid in person_ids:
        await profile_service.schedule_summary_refresh(user_id, pid)
    for pid in pref_person_ids:
        await pref_service.schedule_preference_refresh(user_id, pid)

    return result


async def list_confirmations(
    session: AsyncSession,
    *,
    raw_input_id: int | None = None,
    circle: str | None = None,
) -> list[ConfirmationGroup]:
    """待确认条目，按人分组。归属待定的材料单独一组；核心圈排泛客池前（Batch M1）。

    组顺序必须**稳定**：用户点掉一条时，剩下的组不能换位置。
    所以不能先按 confidence 全局排序再分组（那样组的先后取决于谁有最低分条目，
    点掉最低分那条，这一组就跑到后面去了）。正确做法是先分组，
    再按「归属待定 → 核心圈 → 泛客池」及「组内最新一条的时间」给组排序，
    组内按置信度从低到高（先看不靠谱的）。
    """
    stmt = (
        select(Fact, Person.nickname, Person.status, Relationship.circle)
        .join(Person, Person.id == Fact.person_id)
        .outerjoin(Relationship, Relationship.person_id == Person.id)
        .where(Fact.status == "pending")
        .order_by(Fact.created_at.desc())
    )
    if raw_input_id is not None:
        # v3.8（docs/50 F2）：投喂页「查看这批抽出了什么」按材料过滤（R-08 限定来源类型）
        stmt = stmt.where(
            Fact.source_type.in_(("screenshot", "text")), Fact.source_id == raw_input_id
        )
    rows = (await session.execute(stmt)).all()

    # 批量查出冲突旧事实正文，避免 N+1
    conflict_ids = {
        fact.conflicts_with_fact_id
        for fact, _, _, _ in rows
        if fact.conflicts_with_fact_id is not None
    }
    conflict_map: dict[int, str] = {}
    if conflict_ids:
        conflict_rows = (
            await session.execute(
                select(Fact.id, Fact.content).where(Fact.id.in_(conflict_ids))
            )
        ).all()
        conflict_map = {int(fid): str(fcontent) for fid, fcontent in conflict_rows if fid}

    grouped: dict[int | None, ConfirmationGroup] = {}
    for fact, nickname, person_status, person_circle in rows:
        group = grouped.setdefault(
            fact.person_id,
            ConfirmationGroup(
                person_id=fact.person_id,
                nickname=nickname,
                items=[],
                person_status=person_status,
                person_circle=person_circle or "core",
            ),
        )
        group.items.append(
            ConfirmationItem(
                id=fact.id or 0,
                content=fact.content,
                category=fact.category,
                confidence=fact.confidence,
                evidence=fact.evidence,
                raw_input_id=fact.source_id,
                created_at=fact.created_at,
                layer=fact.layer,
                has_image=fact.source_type == "screenshot" and fact.source_id is not None,
                conflicts_with_fact_id=fact.conflicts_with_fact_id,
                conflicts_with_content=(
                    conflict_map.get(fact.conflicts_with_fact_id)
                    if fact.conflicts_with_fact_id is not None
                    else None
                ),
            )
        )

    # D-16：待确认的事件与往来也进队列。生日 / 金额抽错代价最高，
    # 所以 confidence 记 0.0 —— 组内排序是「置信度低的在前」，它们会被顶到最上面。
    event_stmt = (
        select(Event, Person.nickname, Person.status, Relationship.circle)
        .outerjoin(Person, Person.id == Event.person_id)
        .outerjoin(Relationship, Relationship.person_id == Person.id)
        .where(Event.status == "pending")
        .order_by(Event.created_at.desc())
    )
    if raw_input_id is not None:
        event_stmt = event_stmt.where(
            Event.source_type.in_(("screenshot", "text")), Event.source_id == raw_input_id
        )
    event_rows = (await session.execute(event_stmt)).all()
    for event, nickname, person_status, person_circle in event_rows:
        group = grouped.setdefault(
            event.person_id,
            ConfirmationGroup(
                person_id=event.person_id,
                nickname=nickname or "未挂人",
                items=[],
                person_status=person_status,
                person_circle=person_circle if event.person_id is not None else None,
            ),
        )
        group.items.append(
            ConfirmationItem(
                id=event.id or 0,
                content=f"{event.title}（{event.occurs_on.isoformat()}）",
                category=f"event:{event.type}",
                confidence=0.0,
                evidence=None,
                raw_input_id=event.source_id if event.source_type == "screenshot" else None,
                created_at=event.created_at,
                kind="event",
                extra={
                    "type": event.type,
                    "title": event.title,
                    "occurs_on": event.occurs_on.isoformat(),
                    "rrule": event.rrule,
                    "lunar": event.lunar,
                },
                has_image=event.source_type == "screenshot" and event.source_id is not None,
            )
        )

    ledger_stmt = (
        select(Ledger, Person.nickname, Person.status, Relationship.circle)
        .join(Person, Person.id == Ledger.person_id)
        .outerjoin(Relationship, Relationship.person_id == Person.id)
        .where(Ledger.status == "pending")
        .order_by(Ledger.created_at.desc())
    )
    if raw_input_id is not None:
        ledger_stmt = ledger_stmt.where(
            Ledger.source_type.in_(("screenshot", "text")), Ledger.source_id == raw_input_id
        )
    ledger_rows = (await session.execute(ledger_stmt)).all()
    for entry, nickname, person_status, person_circle in ledger_rows:
        group = grouped.setdefault(
            entry.person_id,
            ConfirmationGroup(
                person_id=entry.person_id,
                nickname=nickname,
                items=[],
                person_status=person_status,
                person_circle=person_circle or "core",
            ),
        )
        direction = "他给我" if entry.direction == "in" else "我给他"
        occurred = entry.occurred_at.isoformat()
        group.items.append(
            ConfirmationItem(
                id=entry.id or 0,
                content=f"{direction} {entry.kind} {entry.amount} 元（{occurred}）",
                category=f"ledger:{entry.kind}",
                confidence=0.0,
                evidence=entry.note,
                raw_input_id=entry.source_id if entry.source_type == "screenshot" else None,
                created_at=entry.created_at,
                kind="ledger",
                extra={
                    "direction": entry.direction,
                    "kind": entry.kind,
                    "amount": str(entry.amount),
                    "occurred_at": entry.occurred_at.isoformat(),
                    "due_date": entry.due_date.isoformat() if entry.due_date else None,
                    "note": entry.note,
                },
                has_image=entry.source_type == "screenshot" and entry.source_id is not None,
            )
        )

    # D-11：AI 抽出来的新人。它和这个人名下的事实共用同一个分组（同一个 person_id）。
    # 按 raw_input_id 过滤时也要带出该材料关联的 pending 新人（raw_input.person_id 或本批条目）。
    pending_person_stmt = (
        select(Person, Relationship.circle)
        .outerjoin(Relationship, Relationship.person_id == Person.id)
        .where(Person.status == "pending")
        .order_by(Person.created_at.desc())
    )
    if raw_input_id is not None:
        linked_person_ids = {pid for pid in grouped if isinstance(pid, int) and pid > 0}
        raw_person_subq = select(RawInput.person_id).where(
            RawInput.id == raw_input_id,
            RawInput.person_id.is_not(None),
        )
        match_cond = Person.id.in_(raw_person_subq)
        if linked_person_ids:
            match_cond = or_(match_cond, Person.id.in_(linked_person_ids))
        pending_person_stmt = pending_person_stmt.where(match_cond)

    pending_persons = (await session.execute(pending_person_stmt)).all()
    for person, person_circle in pending_persons:
        resolved_circle = person_circle or "pool"
        group = grouped.setdefault(
            person.id,
            ConfirmationGroup(
                person_id=person.id,
                nickname=person.nickname,
                items=[],
                person_status=person.status,
                person_circle=resolved_circle,
            ),
        )
        group.person_status = person.status
        group.person_circle = resolved_circle
        group.items.append(
            ConfirmationItem(
                id=person.id or 0,
                content=f"新联系人：{person.nickname}",
                category="new_person",
                confidence=person.detected_name_confidence or 0.0,
                evidence=None,
                raw_input_id=None,
                created_at=person.created_at,
                kind="new_person",
                extra={
                    "detected_name": person.nickname,
                    "confidence": person.detected_name_confidence,
                    "suggested_circle": resolved_circle,
                },
            )
        )

    # 归属待定：识别出来是聊天，但没判出是谁 → 用对话原文让用户指人
    unattributed_stmt = (
        select(RawInput)
        .where(RawInput.person_id.is_(None), RawInput.status == "done")
        .order_by(RawInput.created_at.desc())
    )
    if raw_input_id is not None:
        unattributed_stmt = unattributed_stmt.where(RawInput.id == raw_input_id)
    else:
        unattributed_stmt = unattributed_stmt.limit(20)
    pending_person = (await session.execute(unattributed_stmt)).scalars().all()

    if pending_person:
        # 一次取回这批材料的全部对话片段，在内存里取每组的第一句。
        # 原来是每条材料再查一次（20 条 = 20 次查询）；这里一次查询拿回来，
        # 材料最多 20 条、每条几句，内存里过一遍的代价可以忽略。
        raw_input_ids = [item.id for item in pending_person if item.id is not None]
        segment_rows = (
            await session.execute(
                select(ChatSegment.raw_input_id, ChatSegment.content)
                .where(ChatSegment.raw_input_id.in_(raw_input_ids))
                .order_by(ChatSegment.raw_input_id, ChatSegment.seq)
            )
        ).all()
        # 结果已按 (raw_input_id, seq) 排好，setdefault 保留的就是 seq 最小那句
        first_text: dict[int, str] = {}
        for seg_raw_id, content in segment_rows:
            first_text.setdefault(seg_raw_id, content)

        items: list[ConfirmationItem] = []
        for raw_input in pending_person:
            content = first_text.get(raw_input.id)
            items.append(
                ConfirmationItem(
                    id=raw_input.id or 0,
                    content=content if content is not None else "（这条材料没识别出对话）",
                    category="unassigned",
                    confidence=0.0,
                    evidence=None,
                    raw_input_id=raw_input.id,
                    created_at=raw_input.created_at,
                    kind="unassigned",
                    has_image=raw_input.kind == "screenshot",
                )
            )
        grouped[0] = ConfirmationGroup(person_id=None, nickname="归属待定", items=items)

    groups = list(grouped.values())
    if circle in ("core", "pool"):
        groups = [group for group in groups if group.person_circle == circle]

    for group in groups:
        # 组内：置信度低的在前，同分时新的在前
        group.items.sort(key=lambda item: (item.confidence, -item.created_at.timestamp()))

    # 组间：待定组永远第一 → 核心圈第二 → 泛客池第三，组内按最新一条倒序。
    def _group_key(group: ConfirmationGroup) -> tuple[int, float]:
        latest = max(item.created_at for item in group.items)
        if group.person_id is None:
            rank = 0
        elif group.person_circle == "pool":
            rank = 2
        else:
            rank = 1
        return (rank, -latest.timestamp())

    groups.sort(key=_group_key)
    return groups


# ── v1.1.0 模块 1：单条软撤销 / 批次明细查询 / 一键整批撤销 ──────────────


async def revoke_fact(session: AsyncSession, fact_id: int, user_id: int) -> ConfirmResult:
    """软撤销一条事实（confirmed/pending → revoked），清理检索切片、重算标签并写审计。"""
    fact = await session.get(Fact, fact_id)
    if fact is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条事实", status_code=404)
    if fact.status == "revoked":
        return ConfirmResult(
            fact_id=fact_id, status="revoked", cascaded={"already_revoked": True}
        )
    if fact.status == "rejected":
        raise AppError(ErrorCode.INVALID_STATE, "已驳回的事实不能撤销", status_code=400)

    before = {
        "status": fact.status,
        "category": fact.category,
        "layer": fact.layer,
        "scene_role": fact.scene_role,
        "ends_at": fact.ends_at,
    }
    fact.status = "revoked"
    session.add(fact)
    # 若该事实曾替代过旧习惯（superseded_by），撤销时仅恢复 confirmed 态旧事实并重算向量
    restored_rows = (
        await session.execute(
            update(Fact)
            .where(Fact.superseded_by == fact_id, Fact.status == "confirmed")
            .values(superseded_by=None)
            .returning(Fact.id)
        )
    ).scalars().all()
    restored_ids = [int(rid) for rid in restored_rows if rid is not None]
    await session.execute(
        delete(VectorChunk).where(
            VectorChunk.source_type == "fact",
            VectorChunk.source_id == fact_id,
        )
    )
    await session.flush()
    await profile_service.rebuild_tags(session, person_id=fact.person_id, user_id=user_id)
    person = await session.get(Person, fact.person_id)
    if person is not None:
        person.summary_stale = True
        session.add(person)

    raw_id = fact.source_id if fact.source_type in ("screenshot", "text") else None
    await record_entity_edit_feedback(
        session,
        extraction_log_id=fact.extraction_log_id,
        raw_input_id=raw_id,
        action="revoke",
        entity_type="fact",
        entity_id=fact_id,
        before=before,
        after={"status": "revoked", "category": fact.category, "layer": fact.layer},
        category=fact.category,
    )
    await session.commit()
    if restored_ids:
        await rag.schedule_index_facts_batch(user_id, restored_ids)
    profile_service.mark_summary_dirty(user_id, fact.person_id)
    return ConfirmResult(fact_id=fact_id, status="revoked", cascaded={"kind": "fact"})


async def revoke_event(session: AsyncSession, event_id: int) -> ConfirmResult:
    """软撤销一条事件（confirmed/pending → revoked），并写审计。"""
    event = await session.get(Event, event_id)
    if event is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个事件", status_code=404)
    if event.status == "revoked":
        return ConfirmResult(
            fact_id=event_id, status="revoked", cascaded={"already_revoked": True}
        )
    if event.status == "rejected":
        raise AppError(ErrorCode.INVALID_STATE, "已驳回的事件不能撤销", status_code=400)

    before = {"status": event.status, "type": event.type, "occurs_on": event.occurs_on}
    event.status = "revoked"
    session.add(event)
    if event.person_id is not None:
        person = await session.get(Person, event.person_id)
        if person is not None:
            person.summary_stale = True
            session.add(person)

    raw_id = event.source_id if event.source_type in ("screenshot", "text") else None
    await record_entity_edit_feedback(
        session,
        extraction_log_id=event.extraction_log_id,
        raw_input_id=raw_id,
        action="revoke",
        entity_type="event",
        entity_id=event_id,
        before=before,
        after={"status": "revoked", "type": event.type, "occurs_on": event.occurs_on},
        category=f"event:{event.type}",
    )
    await session.commit()
    return ConfirmResult(fact_id=event_id, status="revoked", cascaded={"kind": "event"})


async def revoke_ledger(session: AsyncSession, ledger_id: int) -> ConfirmResult:
    """软撤销一笔往来（confirmed/pending → revoked），重算累计、同步结款事件并写审计。"""
    entry = await session.get(Ledger, ledger_id)
    if entry is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这笔往来", status_code=404)
    if entry.status == "revoked":
        return ConfirmResult(
            fact_id=ledger_id, status="revoked", cascaded={"already_revoked": True}
        )
    if entry.status == "rejected":
        raise AppError(ErrorCode.INVALID_STATE, "已驳回的往来不能撤销", status_code=400)

    before = {
        "status": entry.status,
        "direction": entry.direction,
        "kind": entry.kind,
        "amount": entry.amount,
        "occurred_at": entry.occurred_at,
    }
    entry.status = "revoked"
    session.add(entry)
    await session.flush()
    await ledger_service.recalc_totals(session, entry.person_id)
    await ledger_service.sync_due_event(session, entry)
    person = await session.get(Person, entry.person_id)
    if person is not None:
        person.summary_stale = True
        session.add(person)

    raw_id = entry.source_id if entry.source_type in ("screenshot", "text") else None
    await record_entity_edit_feedback(
        session,
        extraction_log_id=entry.extraction_log_id,
        raw_input_id=raw_id,
        action="revoke",
        entity_type="ledger",
        entity_id=ledger_id,
        before=before,
        after={"status": "revoked", "direction": entry.direction, "kind": entry.kind},
        category=f"ledger:{entry.kind}",
    )
    await session.commit()
    return ConfirmResult(
        fact_id=ledger_id,
        status="revoked",
        cascaded={"kind": "ledger", "totals_recalculated": True},
    )


async def get_extraction_detail(session: AsyncSession, log_id: int) -> dict[str, Any]:
    """查询单次抽取批次明细（供轻量提示条「查看」抽屉展示与一键撤销核对）。"""
    log_row = await session.get(ExtractionLog, log_id)
    if log_row is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条抽取批次", status_code=404)

    facts = list(
        (
            await session.execute(
                select(Fact).where(Fact.extraction_log_id == log_id).order_by(Fact.id)
            )
        )
        .scalars()
        .all()
    )
    events = list(
        (
            await session.execute(
                select(Event).where(Event.extraction_log_id == log_id).order_by(Event.id)
            )
        )
        .scalars()
        .all()
    )
    ledgers = list(
        (
            await session.execute(
                select(Ledger).where(Ledger.extraction_log_id == log_id).order_by(Ledger.id)
            )
        )
        .scalars()
        .all()
    )
    parsed = log_row.parsed_output if isinstance(log_row.parsed_output, dict) else {}
    pids = {
        pid
        for pid in (
            *(f.person_id for f in facts),
            *(e.person_id for e in events),
            *(item.person_id for item in ledgers),
        )
        if pid is not None
    }
    person_names: dict[int, str] = {}
    if pids:
        name_rows = (
            await session.execute(select(Person.id, Person.nickname).where(Person.id.in_(pids)))
        ).all()
        person_names = {int(row[0]): str(row[1]) for row in name_rows if row[0] is not None}

    from app.services import extract as extract_service

    written_items = extract_service.build_written_items(
        [f for f in facts if f.status != "revoked"],
        [e for e in events if e.status != "revoked"],
        [item for item in ledgers if item.status != "revoked"],
        person_names=person_names,
    )
    return {
        "extraction_log_id": log_row.id,
        "raw_input_id": log_row.raw_input_id,
        "person_id": parsed.get("person_id"),
        "prompt_version": log_row.prompt_version,
        "model_name": log_row.model_name,
        "user_action": log_row.user_action,
        "auto_applied_count": int(parsed.get("auto_applied_count") or 0),
        "added_persona_tags": list(parsed.get("added_persona_tags") or []),
        "user_edits": log_row.user_edits,
        "created_at": log_row.created_at,
        "written_items": written_items,
        "facts": [
            {
                "id": f.id,
                "person_id": f.person_id,
                "content": f.content,
                "category": f.category,
                "layer": f.layer,
                "scene_role": f.scene_role,
                "ends_at": f.ends_at.isoformat() if f.ends_at else None,
                "evidence": f.evidence,
                "status": f.status,
            }
            for f in facts
        ],
        "events": [
            {
                "id": e.id,
                "person_id": e.person_id,
                "type": e.type,
                "title": e.title,
                "occurs_on": e.occurs_on.isoformat(),
                "status": e.status,
            }
            for e in events
        ],
        "ledgers": [
            {
                "id": item.id,
                "person_id": item.person_id,
                "direction": item.direction,
                "kind": item.kind,
                "amount": str(item.amount),
                "occurred_at": item.occurred_at.isoformat(),
                "note": item.note,
                "status": item.status,
            }
            for item in ledgers
        ],
    }


async def revoke_extraction_batch(
    session: AsyncSession, log_id: int, user_id: int
) -> dict[str, Any]:
    """整批一键撤销：回滚该 extraction_log_id 下全部 facts/events/ledger 与新增 persona_tags。"""
    log_row = await session.get(ExtractionLog, log_id)
    if log_row is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条抽取批次", status_code=404)

    facts = list(
        (
            await session.execute(
                select(Fact).where(
                    Fact.extraction_log_id == log_id,
                    Fact.status.in_(("confirmed", "pending")),
                )
            )
        )
        .scalars()
        .all()
    )
    events = list(
        (
            await session.execute(
                select(Event).where(
                    Event.extraction_log_id == log_id,
                    Event.status.in_(("confirmed", "pending")),
                )
            )
        )
        .scalars()
        .all()
    )
    ledgers = list(
        (
            await session.execute(
                select(Ledger).where(
                    Ledger.extraction_log_id == log_id,
                    Ledger.status.in_(("confirmed", "pending")),
                )
            )
        )
        .scalars()
        .all()
    )

    fact_ids = [int(f.id) for f in facts if f.id is not None]
    affected_person_ids: set[int] = set()
    ledger_person_ids: set[int] = set()

    for f in facts:
        f.status = "revoked"
        session.add(f)
        affected_person_ids.add(f.person_id)
    restored_ids: list[int] = []
    if fact_ids:
        restored_rows = (
            await session.execute(
                update(Fact)
                .where(Fact.superseded_by.in_(fact_ids), Fact.status == "confirmed")
                .values(superseded_by=None)
                .returning(Fact.id)
            )
        ).scalars().all()
        restored_ids = [int(rid) for rid in restored_rows if rid is not None]
        await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == "fact",
                VectorChunk.source_id.in_(fact_ids),
            )
        )

    for e in events:
        e.status = "revoked"
        session.add(e)
        if e.person_id is not None:
            affected_person_ids.add(e.person_id)

    for item in ledgers:
        item.status = "revoked"
        session.add(item)
        affected_person_ids.add(item.person_id)
        ledger_person_ids.add(item.person_id)

    # 回滚本批新增的 persona_tags（只删 parsed_output 记录的新增项）
    parsed = dict(log_row.parsed_output) if isinstance(log_row.parsed_output, dict) else {}
    added_tags = [str(t) for t in (parsed.get("added_persona_tags") or []) if str(t).strip()]
    target_pid = parsed.get("person_id")
    tags_removed: list[str] = []
    if added_tags and isinstance(target_pid, int):
        person = await session.get(Person, target_pid)
        if person is not None and person.persona_tags:
            remove_keys = {t.strip().lower() for t in added_tags}
            remaining = [
                t for t in person.persona_tags if str(t).strip().lower() not in remove_keys
            ]
            tags_removed = [
                t for t in person.persona_tags if str(t).strip().lower() in remove_keys
            ]
            if tags_removed:
                person.persona_tags = remaining
                session.add(person)
                affected_person_ids.add(target_pid)
                parsed["added_persona_tags"] = []
                log_row.parsed_output = parsed

    await session.flush()

    for pid in affected_person_ids:
        await profile_service.rebuild_tags(session, person_id=pid, user_id=user_id)
        person = await session.get(Person, pid)
        if person is not None:
            person.summary_stale = True
            session.add(person)
    for pid in ledger_person_ids:
        await ledger_service.recalc_totals(session, pid)
    for item in ledgers:
        await ledger_service.sync_due_event(session, item)

    total_revoked = len(facts) + len(events) + len(ledgers) + len(tags_removed)
    if total_revoked > 0:
        append_user_edit_event(
            log_row,
            "revoke",
            entity_type="batch",
            entity_id=log_id,
            before={
                "facts_count": len(facts),
                "events_count": len(events),
                "ledgers_count": len(ledgers),
            },
            after={
                "status": "revoked",
                "facts_count": len(facts),
                "events_count": len(events),
                "ledgers_count": len(ledgers),
                "persona_tags_removed": len(tags_removed),
            },
            count_delta=total_revoked,
        )
        session.add(log_row)

    await session.commit()
    if restored_ids:
        await rag.schedule_index_facts_batch(user_id, restored_ids)
    for pid in affected_person_ids:
        profile_service.mark_summary_dirty(user_id, pid)

    return {
        "extraction_log_id": log_id,
        "revoked_facts": len(facts),
        "revoked_events": len(events),
        "revoked_ledgers": len(ledgers),
        "removed_persona_tags": tags_removed,
        "total_revoked": total_revoked,
    }
