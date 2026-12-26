"""v1.1.7 回收站（30 天软删除）、严格隔离示例工作区与克制月度简报业务服务。

硬约束：
  · 零 fastapi 导入，可脱离 HTTP 独立单测
  · 严格依赖 PostgreSQL RLS 隔离租户，查询绝不写 where user_id
  · 日志零隐私（只记 entity_type / entity_id / 计数 / 月份，绝不打印人名或原文）
  · 示例清理仅删除 is_sample = true 的记录，100% 不碰真实业务数据
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, exists, func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event, Reminder
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.perception import PerceptionState
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.todo import Todo
from app.models.vector import VectorChunk

logger = logging.getLogger(__name__)

TRASH_RETENTION_DAYS = 30
LOCAL_TZ = ZoneInfo("Asia/Shanghai")
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")

ENTITY_MODELS: dict[str, type[Any]] = {
    "person": Person,
    "fact": Fact,
    "event": Event,
    "todo": Todo,
    "product": Product,
    "ledger": Ledger,
}

# 表名顺序与子表优先清理顺序（保证先删子表再删 persons）
TABLE_ORDER: tuple[tuple[str, type[Any]], ...] = (
    ("persons", Person),
    ("facts", Fact),
    ("events", Event),
    ("todos", Todo),
    ("products", Product),
    ("ledger", Ledger),
)
CHILD_FIRST_ORDER: tuple[tuple[str, type[Any]], ...] = (
    ("facts", Fact),
    ("events", Event),
    ("todos", Todo),
    ("ledger", Ledger),
    ("products", Product),
    ("persons", Person),
)

_LEDGER_KIND_LABELS: dict[str, str] = {
    "tip": "打赏",
    "order": "订单",
    "gift": "礼赠",
    "payment": "回款",
    "refund": "退款",
}


@dataclass(frozen=True)
class TrashItem:
    """回收站中的单条软删除记录。"""

    entity_type: str
    entity_id: int
    title: str
    subtitle: str | None
    is_sample: bool
    deleted_at: datetime
    expires_at: datetime
    days_remaining: int


@dataclass(frozen=True)
class RestoredItem:
    """从回收站恢复后的回执。"""

    entity_type: str
    entity_id: int
    title: str
    restored_at: datetime


@dataclass(frozen=True)
class SampleCounts:
    """按业务表汇总的 is_sample=true 行数。"""

    persons: int
    facts: int
    events: int
    todos: int
    products: int
    ledger: int

    @property
    def total(self) -> int:
        return (
            self.persons
            + self.facts
            + self.events
            + self.todos
            + self.products
            + self.ledger
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "persons": self.persons,
            "facts": self.facts,
            "events": self.events,
            "todos": self.todos,
            "products": self.products,
            "ledger": self.ledger,
        }


@dataclass(frozen=True)
class SampleLoadResult:
    """加载示例工作区结果。"""

    already_loaded: bool
    counts: SampleCounts
    total: int


@dataclass(frozen=True)
class SamplePreviewResult:
    """清空示例工作区前的精确预览。"""

    has_sample: bool
    counts: SampleCounts
    total: int


@dataclass(frozen=True)
class SampleClearResult:
    """清空示例工作区后的删除统计。"""

    deleted: SampleCounts
    total: int


@dataclass(frozen=True)
class MonthlySummary:
    """克制的月度关系维护简报（零 CRM 虚荣指标）。"""

    month: str
    persons_maintained: int
    facts_recorded: int
    followups_completed: int
    reminders_acted_on: int
    ledger_entries: int
    note: str


def _resolve_model(entity_type: str) -> type[Any]:
    model = ENTITY_MODELS.get(entity_type)
    if model is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "不支持的资源类型",
            status_code=400,
            detail={"allowed": sorted(ENTITY_MODELS)},
        )
    return model


def _describe_entity(entity_type: str, row: Any) -> tuple[str, str | None]:
    """提取回收站展示标题与副标题（仅用于用户本人 UI 回显，不进日志）。"""
    if entity_type == "person":
        return str(row.nickname), row.subject_type
    if entity_type == "fact":
        text_val = str(row.content).strip()
        title = f"{text_val[:40]}…" if len(text_val) > 40 else text_val
        return title, str(row.category)
    if entity_type == "event":
        return str(row.title), f"{row.type} · {row.occurs_on.isoformat()}"
    if entity_type == "todo":
        sub = f"截止 {row.due_date.isoformat()}" if row.due_date else str(row.status)
        return str(row.title), sub
    if entity_type == "product":
        return str(row.name), str(row.category)
    # ledger
    kind_label = _LEDGER_KIND_LABELS.get(str(row.kind), str(row.kind))
    sign = "+" if row.direction == "in" else "-"
    title = f"{kind_label} {sign}¥{row.amount}"
    sub = row.occurred_at.isoformat() if row.occurred_at else None
    return title, sub


def _to_trash_item(
    entity_type: str,
    row: Any,
    *,
    now: datetime,
    retention_days: int = TRASH_RETENTION_DAYS,
) -> TrashItem:
    deleted_at: datetime = row.deleted_at
    if deleted_at.tzinfo is None:
        deleted_at = deleted_at.replace(tzinfo=UTC)
    expires_at = deleted_at + timedelta(days=retention_days)
    remaining_seconds = (expires_at - now).total_seconds()
    days_remaining = max(0, math.ceil(remaining_seconds / 86400)) if remaining_seconds > 0 else 0
    title, subtitle = _describe_entity(entity_type, row)
    return TrashItem(
        entity_type=entity_type,
        entity_id=int(row.id),
        title=title,
        subtitle=subtitle,
        is_sample=bool(row.is_sample),
        deleted_at=deleted_at,
        expires_at=expires_at,
        days_remaining=days_remaining,
    )


async def soft_delete_entity(
    session: AsyncSession,
    entity_type: str,
    entity_id: int,
) -> TrashItem:
    """将核心业务记录软删除移入 30 天回收站（幂等）。"""
    model = _resolve_model(entity_type)
    row = await session.get(model, entity_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到该记录", status_code=404)

    now = datetime.now(UTC)
    if row.deleted_at is None:
        row.deleted_at = now
        session.add(row)
        await session.commit()
        await session.refresh(row)
        logger.info("soft_deleted entity_type=%s entity_id=%s", entity_type, entity_id)
    return _to_trash_item(entity_type, row, now=now)


async def list_trash(
    session: AsyncSession,
    *,
    entity_type: str | None = None,
    limit: int = 100,
) -> list[TrashItem]:
    """列出当前用户回收站中的软删除记录（按删除时间倒序）。"""
    if limit < 1 or limit > 200:
        raise AppError(ErrorCode.VALIDATION_ERROR, "limit 须在 1 到 200 之间", status_code=400)

    if entity_type is not None:
        targets = [(entity_type, _resolve_model(entity_type))]
    else:
        targets = list(ENTITY_MODELS.items())

    now = datetime.now(UTC)
    items: list[TrashItem] = []
    for etype, model in targets:
        stmt = (
            select(model)
            .where(model.deleted_at.is_not(None))
            .order_by(model.deleted_at.desc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()
        for row in rows:
            items.append(_to_trash_item(etype, row, now=now))

    items.sort(key=lambda item: item.deleted_at, reverse=True)
    return items[:limit]


async def restore_trash_item(
    session: AsyncSession,
    entity_type: str,
    entity_id: int,
) -> RestoredItem:
    """从回收站一键恢复单条记录（同样支撑 5 秒撤销 Toast）。"""
    model = _resolve_model(entity_type)
    row = await session.get(model, entity_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到该记录", status_code=404)
    if row.deleted_at is None:
        raise AppError(ErrorCode.INVALID_STATE, "该记录不在回收站中", status_code=400)

    row.deleted_at = None
    session.add(row)
    await session.commit()
    await session.refresh(row)
    title, _ = _describe_entity(entity_type, row)
    logger.info("restored_trash entity_type=%s entity_id=%s", entity_type, entity_id)
    return RestoredItem(
        entity_type=entity_type,
        entity_id=int(row.id),
        title=title,
        restored_at=datetime.now(UTC),
    )


async def count_trash(
    session: AsyncSession,
    *,
    entity_type: str | None = None,
) -> int:
    """精确统计当前用户回收站中的软删除记录总数（不受 limit 截断）。"""
    if entity_type is not None:
        targets = [(entity_type, _resolve_model(entity_type))]
    else:
        targets = list(ENTITY_MODELS.items())

    total = 0
    for _etype, model in targets:
        stmt = select(func.count()).select_from(model).where(model.deleted_at.is_not(None))
        total += int((await session.execute(stmt)).scalar_one())
    return total


def _sample_person_deletable_clauses() -> list[Any]:
    """可安全删除的示例联系人谓词（preview 与 clear 共享单一真相源）。

    防护所有 ON DELETE CASCADE 及关联表：
    - 软删/示例标记表（facts / events / ledger / todos）：存在 is_sample=False 的真实行则保护
    - 无 is_sample 的 ON DELETE CASCADE 表（raw_inputs / chat_segments / perception_states /
      inferred_preferences / reminders / vector_chunks）：存在任何引用行则保护
    """
    return [
        Person.is_sample.is_(True),
        ~exists(select(1).where(Fact.person_id == Person.id, Fact.is_sample.is_(False))),
        ~exists(select(1).where(Event.person_id == Person.id, Event.is_sample.is_(False))),
        ~exists(select(1).where(Ledger.person_id == Person.id, Ledger.is_sample.is_(False))),
        ~exists(select(1).where(Todo.person_id == Person.id, Todo.is_sample.is_(False))),
        ~exists(select(1).where(RawInput.person_id == Person.id)),
        ~exists(select(1).where(ChatSegment.person_id == Person.id)),
        ~exists(select(1).where(PerceptionState.person_id == Person.id)),
        ~exists(select(1).where(InferredPreference.person_id == Person.id)),
        ~exists(select(1).where(Reminder.person_id == Person.id)),
        ~exists(select(1).where(VectorChunk.person_id == Person.id)),
    ]


def _sample_product_deletable_clauses() -> list[Any]:
    """可安全删除的示例产品谓词（preview 与 clear 共享单一真相源）。

    防护 inferred_preferences.product_id ON DELETE CASCADE。
    """
    return [
        Product.is_sample.is_(True),
        ~exists(select(1).where(InferredPreference.product_id == Product.id)),
    ]


def _purge_guard_clauses(table_name: str, cutoff: datetime) -> list[Any]:
    """物理清理过期回收站行时的级联防护：跳过仍存在存活/未过期子记录的父行。"""
    if table_name == "events":
        return [~exists(select(1).where(Reminder.event_id == Event.id))]
    if table_name == "products":
        return [~exists(select(1).where(InferredPreference.product_id == Product.id))]
    if table_name == "persons":
        return [
            ~exists(select(1).where(Fact.person_id == Person.id)),
            ~exists(select(1).where(Event.person_id == Person.id)),
            ~exists(select(1).where(Ledger.person_id == Person.id)),
            ~exists(select(1).where(Todo.person_id == Person.id)),
            ~exists(select(1).where(RawInput.person_id == Person.id)),
            ~exists(select(1).where(ChatSegment.person_id == Person.id)),
            ~exists(select(1).where(PerceptionState.person_id == Person.id)),
            ~exists(select(1).where(InferredPreference.person_id == Person.id)),
            ~exists(select(1).where(Reminder.person_id == Person.id)),
            ~exists(select(1).where(VectorChunk.person_id == Person.id)),
        ]
    _ = cutoff
    return []


async def purge_expired_trash(
    session: AsyncSession,
    *,
    days: int = TRASH_RETENTION_DAYS,
    now: datetime | None = None,
) -> dict[str, int]:
    """物理清理超过保留期（默认 30 天）的软删除记录，供定时任务调用。

    在删除父表（events / products / persons）前校验是否仍存在存活/未过期子记录，
    绝不通过 ON DELETE CASCADE 误删仍在生效或仍在保留期内的业务数据。
    """
    if days < 1:
        raise AppError(ErrorCode.VALIDATION_ERROR, "保留天数必须大于等于 1", status_code=400)

    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    counts: dict[str, int] = {}
    total = 0

    for table_name, model in CHILD_FIRST_ORDER:
        clauses = [
            model.deleted_at.is_not(None),
            model.deleted_at <= cutoff,
            *_purge_guard_clauses(table_name, cutoff),
        ]
        result = await session.execute(delete(model).where(*clauses))
        removed = int(result.rowcount or 0)
        counts[table_name] = removed
        total += removed

    await session.commit()
    counts["total"] = total
    logger.info("purged_expired_trash days=%s total=%s", days, total)
    return counts


async def _count_sample_rows(session: AsyncSession) -> SampleCounts:
    """精确统计 6 张核心业务表中 is_sample=true 的总行数（含受保护行与软删除示例行）。"""
    raw: dict[str, int] = {}
    for table_name, model in TABLE_ORDER:
        stmt = select(func.count()).select_from(model).where(model.is_sample.is_(True))
        raw[table_name] = int((await session.execute(stmt)).scalar_one())
    return SampleCounts(
        persons=raw["persons"],
        facts=raw["facts"],
        events=raw["events"],
        todos=raw["todos"],
        products=raw["products"],
        ledger=raw["ledger"],
    )


async def _count_deletable_sample_rows(session: AsyncSession) -> SampleCounts:
    """统计真正可被 clear_sample_workspace 删除的示例行数（与清空谓词 100% 同源）。"""
    raw: dict[str, int] = {}
    for table_name, model in TABLE_ORDER:
        if table_name == "persons":
            clauses = _sample_person_deletable_clauses()
        elif table_name == "products":
            clauses = _sample_product_deletable_clauses()
        else:
            clauses = [model.is_sample.is_(True)]
        stmt = select(func.count()).select_from(model).where(*clauses)
        raw[table_name] = int((await session.execute(stmt)).scalar_one())
    return SampleCounts(
        persons=raw["persons"],
        facts=raw["facts"],
        events=raw["events"],
        todos=raw["todos"],
        products=raw["products"],
        ledger=raw["ledger"],
    )


async def load_sample_workspace(session: AsyncSession, user_id: int) -> SampleLoadResult:
    """加载严格隔离的示例工作区（3 联系人 + 5 产品 + 示例事实/日程/待办/往来）。

    所有写入记录均标记 is_sample=true。幂等：已有示例数据则直接返回现状，不重复灌入。
    """
    existing = await _count_sample_rows(session)
    if existing.total > 0:
        return SampleLoadResult(already_loaded=True, counts=existing, total=existing.total)

    today = datetime.now(LOCAL_TZ).date()
    now = datetime.now(UTC)

    # 1. 3 位示例联系人 + 对应关系状态
    p1 = Person(
        user_id=user_id,
        nickname="林婉清（示例）",
        aliases=["林姐"],
        note="示例档案：偏好简约高质感茶礼，忌群发模板祝福。",
        status="confirmed",
        subject_type="personal",
        persona_tags=["企业老板娘", "礼赠常客"],
        is_sample=True,
    )
    p2 = Person(
        user_id=user_id,
        nickname="周明远（示例）",
        aliases=["周总"],
        note="示例档案：季度采购复购客户，周三下午方便沟通。",
        status="confirmed",
        subject_type="personal",
        persona_tags=["公司负责人"],
        is_sample=True,
    )
    p3 = Person(
        user_id=user_id,
        nickname="陈思琪（示例）",
        aliases=["思琪"],
        note="示例档案：老客转介绍，刚咨询节令伴手礼。",
        status="confirmed",
        subject_type="personal",
        persona_tags=["新客试单"],
        is_sample=True,
    )
    session.add_all([p1, p2, p3])
    await session.flush()

    assert p1.id is not None and p2.id is not None and p3.id is not None

    session.add_all(
        [
            Relationship(
                user_id=user_id,
                person_id=p1.id,
                roles=["ge_jie"],
                stage="core",
                value_tier="high",
                circle="core",
                taboo=["群发模板祝福", "过度推销"],
                last_interaction_at=now - timedelta(days=2),
            ),
            Relationship(
                user_id=user_id,
                person_id=p2.id,
                roles=["customer", "decision_maker"],
                stage="familiar",
                value_tier="mid",
                circle="core",
                last_interaction_at=now - timedelta(days=5),
            ),
            Relationship(
                user_id=user_id,
                person_id=p3.id,
                roles=["customer"],
                stage="new",
                value_tier="unknown",
                circle="pool",
                last_interaction_at=now - timedelta(days=1),
            ),
        ]
    )

    # 2. 5 件示例产品
    sample_products = [
        Product(
            user_id=user_id,
            name="明前龙井礼盒（示例）",
            category="茶礼",
            price_min=Decimal("380.00"),
            price_max=Decimal("580.00"),
            status="active",
            selling_points="头采明前嫩芽，素雅木盒装，适合商务与长辈礼赠。",
            scene_tags=["节令送礼", "拜访长辈"],
            target_audience="注重品质的熟客与企业采购",
            is_sample=True,
        ),
        Product(
            user_id=user_id,
            name="手工真丝丝巾（示例）",
            category="配饰",
            price_min=Decimal("420.00"),
            price_max=Decimal("680.00"),
            status="active",
            selling_points="低饱和莫兰迪配色，轻盈礼袋包装。",
            scene_tags=["生日礼", "女性客户"],
            target_audience="核心女客与老板娘圈层",
            is_sample=True,
        ),
        Product(
            user_id=user_id,
            name="定制手写贺卡套装（示例）",
            category="伴手礼",
            price_min=Decimal("68.00"),
            price_max=Decimal("128.00"),
            status="active",
            selling_points="棉纸烫印，可附手写问候语，提升温度而不显刻意。",
            scene_tags=["随礼加配", "复购答谢"],
            target_audience="全客群",
            is_sample=True,
        ),
        Product(
            user_id=user_id,
            name="云南古树熟普茶饼（示例）",
            category="茶礼",
            price_min=Decimal("260.00"),
            price_max=Decimal("480.00"),
            status="active",
            selling_points="口感温润养胃，适合秋冬日常品饮。",
            scene_tags=["日常回访", "企业采购"],
            target_audience="偏好熟茶与商务茶叙客户",
            is_sample=True,
        ),
        Product(
            user_id=user_id,
            name="季节鲜果精选礼箱（示例）",
            category="节令礼盒",
            price_min=Decimal("198.00"),
            price_max=Decimal("328.00"),
            status="seasonal",
            selling_points="当季直采顺丰冷链，适合家庭分享。",
            scene_tags=["新客试单", "家庭分享"],
            target_audience="首次下单与年轻家庭客群",
            is_sample=True,
        ),
    ]
    session.add_all(sample_products)

    # 3. 示例事实（全部 is_sample=True）
    sample_facts = [
        Fact(
            user_id=user_id,
            person_id=p1.id,
            content="日常偏爱清淡绿茶，几乎不喝咖啡。",
            category="preference",
            confidence=1.0,
            source_type="manual",
            evidence="示例工作区预置",
            status="confirmed",
            captured_by="manual",
            captured_at=now,
            last_confirmed_at=now,
            is_sample=True,
        ),
        Fact(
            user_id=user_id,
            person_id=p1.id,
            content="非常介意群发模板式节日问候，喜欢简短真诚的一句话。",
            category="taboo",
            confidence=1.0,
            source_type="manual",
            evidence="示例工作区预置",
            status="confirmed",
            captured_by="manual",
            captured_at=now,
            last_confirmed_at=now,
            is_sample=True,
        ),
        Fact(
            user_id=user_id,
            person_id=p2.id,
            content="每季度末采购 15-20 份客户伴手礼，单份预算 300-500 元。",
            category="structure",
            confidence=1.0,
            source_type="manual",
            evidence="示例工作区预置",
            status="confirmed",
            captured_by="manual",
            captured_at=now,
            last_confirmed_at=now,
            is_sample=True,
        ),
        Fact(
            user_id=user_id,
            person_id=p3.id,
            content="下月准备给家中长辈挑选节令礼盒，希望包装简洁大方。",
            category="situation",
            confidence=1.0,
            source_type="manual",
            evidence="示例工作区预置",
            status="confirmed",
            captured_by="manual",
            captured_at=now,
            last_confirmed_at=now,
            is_sample=True,
        ),
    ]
    session.add_all(sample_facts)

    # 4. 示例日程事件（全部 is_sample=True）
    sample_events = [
        Event(
            user_id=user_id,
            person_id=p1.id,
            type="birthday",
            title="林婉清（示例）生日",
            occurs_on=today + timedelta(days=12),
            source_type="manual",
            status="confirmed",
            confirmed_at=now,
            is_sample=True,
        ),
        Event(
            user_id=user_id,
            person_id=p2.id,
            type="custom",
            title="季度礼盒复购沟通（示例）",
            occurs_on=today + timedelta(days=5),
            source_type="manual",
            status="confirmed",
            confirmed_at=now,
            is_sample=True,
        ),
    ]
    session.add_all(sample_events)

    # 5. 示例待办 & 示例往来（全部 is_sample=True）
    session.add_all(
        [
            Todo(
                user_id=user_id,
                person_id=p1.id,
                title="准备明前龙井试饮小样（示例）",
                source="manual",
                due_date=today + timedelta(days=2),
                status="open",
                is_sample=True,
            ),
            Ledger(
                user_id=user_id,
                person_id=p1.id,
                direction="in",
                kind="order",
                amount=Decimal("580.00"),
                occurred_at=today - timedelta(days=3),
                note="示例往来：明前龙井礼盒",
                source_type="manual",
                status="confirmed",
                confirmed_at=now,
                is_sample=True,
            ),
        ]
    )

    await session.commit()
    counts = await _count_sample_rows(session)
    logger.info("loaded_sample_workspace total=%s", counts.total)
    return SampleLoadResult(already_loaded=False, counts=counts, total=counts.total)


async def preview_clear_sample(session: AsyncSession) -> SamplePreviewResult:
    """清空前预览：与 clear_sample_workspace 共享可删除谓词，绝不包含真实或受保护数据。"""
    counts = await _count_deletable_sample_rows(session)
    return SamplePreviewResult(
        has_sample=counts.total > 0,
        counts=counts,
        total=counts.total,
    )


async def clear_sample_workspace(session: AsyncSession) -> SampleClearResult:
    """严格清空示例工作区：100% 仅删除可安全清除的 is_sample=true 行，绝不触碰真实数据。"""
    removed: dict[str, int] = {}

    # 子表先删（仅 is_sample=true）
    for table_name, model in (
        ("facts", Fact),
        ("events", Event),
        ("todos", Todo),
        ("ledger", Ledger),
    ):
        res = await session.execute(delete(model).where(model.is_sample.is_(True)))
        removed[table_name] = int(res.rowcount or 0)

    # 删示例产品（防护 inferred_preferences.product_id ON DELETE CASCADE）
    product_res = await session.execute(delete(Product).where(*_sample_product_deletable_clauses()))
    removed["products"] = int(product_res.rowcount or 0)

    # 删示例联系人（防护全部 ON DELETE CASCADE 与关联表，避免误删挂在示例人下的真实数据）
    person_res = await session.execute(delete(Person).where(*_sample_person_deletable_clauses()))
    removed["persons"] = int(person_res.rowcount or 0)

    await session.commit()
    counts = SampleCounts(
        persons=removed["persons"],
        facts=removed["facts"],
        events=removed["events"],
        todos=removed["todos"],
        products=removed["products"],
        ledger=removed["ledger"],
    )
    logger.info("cleared_sample_workspace total=%s", counts.total)
    return SampleClearResult(deleted=counts, total=counts.total)


def _parse_month_window(month: str | None) -> tuple[str, date, date, datetime, datetime]:
    if month is None:
        now_local = datetime.now(LOCAL_TZ)
        year, mon = now_local.year, now_local.month
        month_str = f"{year:04d}-{mon:02d}"
    else:
        matched = _MONTH_RE.match(month.strip())
        if not matched:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "月份格式应为 YYYY-MM",
                status_code=400,
            )
        year, mon = int(matched.group(1)), int(matched.group(2))
        month_str = f"{year:04d}-{mon:02d}"

    start_date = date(year, mon, 1)
    if mon == 12:
        end_date = date(year + 1, 1, 1)
    else:
        end_date = date(year, mon + 1, 1)

    start_dt = datetime(start_date.year, start_date.month, 1, tzinfo=LOCAL_TZ)
    end_dt = datetime(end_date.year, end_date.month, 1, tzinfo=LOCAL_TZ)
    return month_str, start_date, end_date, start_dt, end_dt


async def get_monthly_summary(
    session: AsyncSession,
    *,
    month: str | None = None,
) -> MonthlySummary:
    """计算克制的月度维护简报（自动排除示例数据与回收站软删除记录）。"""
    month_str, start_date, end_date, start_dt, end_dt = _parse_month_window(month)

    # 1. 本月沉淀的已确认事实（排除软删除父联系人）
    facts_recorded = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Fact)
                .join(Person, Fact.person_id == Person.id)
                .where(
                    Person.deleted_at.is_(None),
                    Person.is_sample.is_(False),
                    Fact.deleted_at.is_(None),
                    Fact.is_sample.is_(False),
                    Fact.status == "confirmed",
                    Fact.created_at >= start_dt,
                    Fact.created_at < end_dt,
                )
            )
        ).scalar_one()
    )

    # 2. 本月完成的跟进待办（关联联系人时排除软删除/示例父联系人）
    followups_completed = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Todo)
                .outerjoin(Person, Todo.person_id == Person.id)
                .where(
                    or_(
                        Todo.person_id.is_(None),
                        and_(Person.deleted_at.is_(None), Person.is_sample.is_(False)),
                    ),
                    Todo.deleted_at.is_(None),
                    Todo.is_sample.is_(False),
                    Todo.status == "done",
                    Todo.done_at.is_not(None),
                    Todo.done_at >= start_dt,
                    Todo.done_at < end_dt,
                )
            )
        ).scalar_one()
    )

    # 3. 本月已响应提醒（排除软删除/示例事件及父联系人；按 sent_at/created_at 统计而非 remind_on）
    reminder_ts = func.coalesce(Reminder.sent_at, Reminder.created_at)
    reminders_acted_on = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Reminder)
                .join(Event, Reminder.event_id == Event.id)
                .outerjoin(Person, Event.person_id == Person.id)
                .where(
                    Event.deleted_at.is_(None),
                    Event.is_sample.is_(False),
                    or_(
                        Event.person_id.is_(None),
                        and_(Person.deleted_at.is_(None), Person.is_sample.is_(False)),
                    ),
                    Reminder.status == "clicked",
                    reminder_ts >= start_dt,
                    reminder_ts < end_dt,
                )
            )
        ).scalar_one()
    )

    # 4. 本月确认往来笔数（排除软删除父联系人）
    ledger_entries = int(
        (
            await session.execute(
                select(func.count())
                .select_from(Ledger)
                .join(Person, Ledger.person_id == Person.id)
                .where(
                    Person.deleted_at.is_(None),
                    Person.is_sample.is_(False),
                    Ledger.deleted_at.is_(None),
                    Ledger.is_sample.is_(False),
                    Ledger.status == "confirmed",
                    Ledger.occurred_at >= start_date,
                    Ledger.occurred_at < end_date,
                )
            )
        ).scalar_one()
    )

    # 5. 本月维护过的活跃联系人（去重：新建/记事实/完待办/记往来/确认日程/响应提醒）
    event_ts = func.coalesce(Event.confirmed_at, Event.created_at)
    touched_ids_subq = union(
        select(Person.id.label("pid")).where(
            Person.deleted_at.is_(None),
            Person.is_sample.is_(False),
            Person.status == "confirmed",
            Person.created_at >= start_dt,
            Person.created_at < end_dt,
        ),
        select(Fact.person_id.label("pid")).where(
            Fact.deleted_at.is_(None),
            Fact.is_sample.is_(False),
            Fact.status == "confirmed",
            Fact.created_at >= start_dt,
            Fact.created_at < end_dt,
        ),
        select(Todo.person_id.label("pid")).where(
            Todo.deleted_at.is_(None),
            Todo.is_sample.is_(False),
            Todo.status == "done",
            Todo.person_id.is_not(None),
            Todo.done_at.is_not(None),
            Todo.done_at >= start_dt,
            Todo.done_at < end_dt,
        ),
        select(Ledger.person_id.label("pid")).where(
            Ledger.deleted_at.is_(None),
            Ledger.is_sample.is_(False),
            Ledger.status == "confirmed",
            Ledger.occurred_at >= start_date,
            Ledger.occurred_at < end_date,
        ),
        select(Event.person_id.label("pid")).where(
            Event.deleted_at.is_(None),
            Event.is_sample.is_(False),
            Event.status == "confirmed",
            Event.person_id.is_not(None),
            event_ts >= start_dt,
            event_ts < end_dt,
        ),
        select(func.coalesce(Reminder.person_id, Event.person_id).label("pid"))
        .select_from(Reminder)
        .join(Event, Reminder.event_id == Event.id)
        .where(
            Event.deleted_at.is_(None),
            Event.is_sample.is_(False),
            Reminder.status == "clicked",
            func.coalesce(Reminder.person_id, Event.person_id).is_not(None),
            reminder_ts >= start_dt,
            reminder_ts < end_dt,
        ),
    ).subquery()

    persons_maintained = int(
        (
            await session.execute(
                select(func.count(func.distinct(Person.id)))
                .select_from(Person)
                .where(
                    Person.deleted_at.is_(None),
                    Person.is_sample.is_(False),
                    Person.status == "confirmed",
                    Person.id.in_(select(touched_ids_subq.c.pid)),
                )
            )
        ).scalar_one()
    )

    total_activity = (
        persons_maintained
        + facts_recorded
        + followups_completed
        + reminders_acted_on
        + ledger_entries
    )
    if total_activity == 0:
        note = f"{month_str} 暂无归档记录，随手投喂一条截图即可开始沉淀。"
    else:
        note = (
            f"{month_str} 维护 {persons_maintained} 位关系档案，"
            f"沉淀 {facts_recorded} 条事实、完成 {followups_completed} 次跟进。"
        )

    logger.info("monthly_summary_computed month=%s persons=%s", month_str, persons_maintained)
    return MonthlySummary(
        month=month_str,
        persons_maintained=persons_maintained,
        facts_recorded=facts_recorded,
        followups_completed=followups_completed,
        reminders_acted_on=reminders_acted_on,
        ledger_entries=ledger_entries,
        note=note,
    )
