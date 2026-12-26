"""提醒：在正确的时间，推一条带依据、能直接用的提醒。

对应文档：specs/09-reminder.md

三条规则：
  ① 建议必须带依据（`reasons` 非空），否则这条提醒降级为"只报日期"
  ② 幂等靠数据库唯一约束 (event_id, remind_on, level)，不靠应用层判断
  ③ 推送失败不影响任务：send 只记状态，不抛异常
"""

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.models.event import Event, Reminder
from app.models.fact import Fact, Tag
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.relationship import Relationship
from app.models.todo import Todo
from app.services import notify, perception, profile
from app.services import preference_inference as pref_service
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v5"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
_BUSY_KEYWORDS = ("忙", "出差", "住院", "生病", "加班", "备考", "赶项目", "开会", "手术")
_RECENT_SITUATION_DAYS = 60

# 各类型的提醒档位（距当天几天）
# 节日是 T-3 而非 T-2：库里 ck_reminder_level 只允许 d7/d3/d0
LEVELS: dict[str, tuple[int, ...]] = {
    "birthday": (7, 3, 0),
    "payment_due": (3, 0),
    "festival": (3,),
    "custom": (3, 0),
}
LEVEL_NAMES = {7: "d7", 3: "d3", 0: "d0"}
# 扫描窗口：未来 7 天
SCAN_DAYS = 7
# Batch M1（docs/67 §3.2）：泛客池仅放行确定性事务提醒（结款到期与手动事件），不触发主动维护/生日
POOL_ALLOWED_EVENT_TYPES = {"payment_due", "custom"}


@dataclass(slots=True)
class ReminderDraft:
    """一条待写库的提醒。"""

    user_id: int
    event_id: int
    person_id: int | None
    remind_on: date
    level: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ScanResult:
    created: int = 0
    sent: int = 0
    failed: int = 0


def _level_name(days: int) -> str:
    return LEVEL_NAMES.get(days, f"d{days}")


def _hits(event_type: str, days_left: int) -> bool:
    """今天是不是该提醒这个事件。"""
    return days_left in LEVELS.get(event_type, ())


async def _person_context(
    session: AsyncSession, person_id: int
) -> tuple[Person | None, Relationship | None, list[Fact], list[Ledger], list[Tag]]:
    person = await session.get(Person, person_id)
    if person is None:
        return None, None, [], [], []
    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    # 拉取全量已确认事实以便双轨分区：禁忌必须全量注入（不因半衰期阈值漏掉），
    # 偏好/习惯/近 60 天近况按权重降序由分区函数筛选。
    facts = await profile.facts_of(session, person_id)
    ledger = list(
        (
            await session.execute(
                select(Ledger)
                .where(Ledger.person_id == person_id, Ledger.status == "confirmed")
                .order_by(Ledger.occurred_at.desc())
                .limit(6)
            )
        )
        .scalars()
        .all()
    )
    # 标签是给模型的"快速画像"，过期的不要（评审 P2-8：这里以前是写死的 []）
    tags = list(
        (
            await session.execute(
                select(Tag)
                .where(
                    Tag.person_id == person_id,
                    (Tag.expires_at.is_(None)) | (Tag.expires_at > datetime.now(UTC)),
                )
                .order_by(Tag.key, Tag.value)
            )
        )
        .scalars()
        .all()
    )
    return person, relationship, facts, ledger, tags


async def _load_person_tags(session: AsyncSession, person_id: int) -> list[PersonTag]:
    """读取人工维护的人设标签，置顶优先。"""
    return list(
        (
            await session.execute(
                select(PersonTag)
                .where(PersonTag.person_id == person_id)
                .order_by(PersonTag.is_pinned.desc(), PersonTag.id.asc())
            )
        )
        .scalars()
        .all()
    )


def _partition_dual_track(
    facts: list[Fact],
    relationship: Relationship | None,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[str], list[str], list[str]]:
    """按双轨防干扰口径切分事实：区块 A（偏好与非忙事近况）vs 区块 B（行为习惯/时机与全量禁忌）。"""
    now = datetime.now(UTC)
    preference_facts: list[dict[str, str]] = []
    recent_situations: list[dict[str, str]] = []
    behavior_habits: list[str] = []
    timing_constraints: list[str] = []
    taboos: list[str] = []
    seen_taboos: set[str] = set()

    for raw_taboo in relationship.taboo if relationship and relationship.taboo else []:
        cleaned = str(raw_taboo).strip()
        if cleaned and cleaned not in seen_taboos:
            seen_taboos.add(cleaned)
            taboos.append(cleaned)

    for fact in facts:
        content = (fact.content or "").strip()
        if not content:
            continue
        if fact.category == "taboo":
            if content not in seen_taboos:
                seen_taboos.add(content)
                taboos.append(content)
            continue

        if fact.weight <= profile.WEIGHT_THRESHOLD:
            continue

        if fact.category == "preference":
            preference_facts.append({"category": fact.category, "content": content})
        elif fact.category == "situation":
            anchor = fact.last_confirmed_at or fact.created_at
            if anchor.tzinfo is None:
                anchor = anchor.replace(tzinfo=UTC)
            if (now - anchor).days <= _RECENT_SITUATION_DAYS:
                if any(word in content for word in _BUSY_KEYWORDS):
                    timing_constraints.append(content)
                else:
                    recent_situations.append({"category": fact.category, "content": content})
        elif fact.category == "structure" or fact.layer == "behavior":
            behavior_habits.append(content)

    return (
        preference_facts[:8],
        recent_situations[:4],
        behavior_habits[:6],
        timing_constraints[:4],
        taboos,
    )


def _render_prompt(
    *,
    level: str,
    event: Event,
    days_left: int,
    person: Person,
    relationship: Relationship | None,
    facts: list[Fact],
    ledger: list[Ledger],
    tags: list[Tag],
    person_tags: list[PersonTag] | None = None,
    matched_products: list[dict[str, Any]] | None = None,
    perception_tier: str | None = None,
    perception_action: str | None = None,
    high_turn_conflict: bool = False,
) -> str:
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_reminder.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AppError(ErrorCode.INTERNAL_ERROR, "提醒模板缺失", status_code=500) from exc

    pref_facts, recent_situations, behavior_habits, timing_constraints, taboos = (
        _partition_dual_track(facts, relationship)
    )
    values = {
        "level": level,
        "perception_tier": perception_tier or "",
        "perception_action": perception_action or "",
        "high_turn_conflict": "true" if high_turn_conflict else "false",
        "event_type": event.type,
        "event_title": event.title,
        "event_date": event.occurs_on.isoformat(),
        "days_left": str(days_left),
        "nickname": person.nickname,
        "stage": relationship.stage if relationship else "new",
        "budget_min": str(relationship.gift_budget_min) if relationship else "",
        "budget_max": str(relationship.gift_budget_max) if relationship else "",
        "summary": person.summary or "",
        "track_a_preferences": json.dumps(pref_facts, ensure_ascii=False),
        "track_a_situations": json.dumps(recent_situations, ensure_ascii=False),
        "person_tags": json.dumps(
            [{"category": pt.category, "label": pt.label} for pt in (person_tags or [])],
            ensure_ascii=False,
        ),
        "tags": json.dumps(
            [{"key": tag.key, "value": tag.value} for tag in tags],
            ensure_ascii=False,
        ),
        "track_a_products": json.dumps(matched_products or [], ensure_ascii=False),
        "track_b_habits": json.dumps(behavior_habits, ensure_ascii=False),
        "track_b_timing": json.dumps(timing_constraints, ensure_ascii=False),
        "track_b_taboos": json.dumps(taboos, ensure_ascii=False),
        "history_ledger": json.dumps(
            [
                {
                    "direction": item.direction,
                    "kind": item.kind,
                    "amount": str(item.amount),
                    "occurred_at": item.occurred_at.isoformat(),
                    "note": item.note,
                }
                for item in ledger
            ],
            ensure_ascii=False,
        ),
        "knowledge_hint": "私域送礼讲究：不重复、不越界、有由头。",
    }
    pattern = re.compile(r"\{(" + "|".join(re.escape(k) for k in values) + r")\}")
    return pattern.sub(lambda match: values[match.group(1)], template)


def _degraded_payload(event: Event, days_left: int) -> dict[str, Any]:
    """模型不可用时的降级内容：只报日期，不编建议。"""
    return {
        "headline": f"{event.title}还有 {days_left} 天",
        "suggestion": "AI 暂时不可用，先自己看看档案里记过什么。",
        "reasons": [f"日历里有这件事：{event.title}（{event.occurs_on.isoformat()}）"],
        "script": "",
        "degraded": True,
    }


async def generate_content(
    session: AsyncSession,
    event: Event,
    person_id: int,
    level: str,
    days_left: int,
    *,
    perception_tier: str | None = None,
    perception_action: str | None = None,
    high_turn_conflict: bool = False,
) -> dict[str, Any]:
    """生成一条完整提醒：事实陈述 + 建议 + 依据 + 话术（含黑名单词后置校验）。"""
    person, relationship, facts, ledger, tags = await _person_context(session, person_id)
    if person is None:
        return _degraded_payload(event, days_left)
    person_tags = await _load_person_tags(session, person_id)
    matched_products: list[dict[str, Any]] = []
    if (
        (relationship is None or relationship.circle == "core")
        and perception_tier != "T1"
        and perception_action != "T1_CARE"
    ):
        active_recs = await pref_service.list_active_preferences(session, person_id)
        matched_products = [
            {
                "name": rec.label,
                "price_label": rec.price_label,
                "is_seasonal": rec.is_seasonal,
                "reason": rec.reason,
            }
            for rec in active_recs
            if rec.kind == "product"
        ][:2]

    prompt = _render_prompt(
        level=level,
        event=event,
        days_left=days_left,
        person=person,
        relationship=relationship,
        facts=facts,
        ledger=ledger,
        tags=tags,
        person_tags=person_tags,
        matched_products=matched_products,
        perception_tier=perception_tier,
        perception_action=perception_action,
        high_turn_conflict=high_turn_conflict,
    )

    try:
        reply = await vision.extract(prompt=prompt, schema={"type": "object"})
        data = reply.parsed
    except AppError as exc:
        logger.warning("reminder content degraded event_id=%s code=%s", event.id, exc.code)
        return _degraded_payload(event, days_left)

    reasons = data.get("reasons") or []
    if not isinstance(reasons, list) or not reasons:
        # 没依据的建议一律降级：宁可只说日期，也不给一句没有来由的"建议送茶叶"
        logger.warning("reminder had no reasons event_id=%s", event.id)
        return _degraded_payload(event, days_left)

    headline = str(data.get("headline") or event.title)
    suggestion = str(data.get("suggestion") or "")
    script = str(data.get("script") or "")

    # v1.1.0 越界黑名单词后置校验：命中禁忌/推销腔/责备词/精确金额对比立即降级安全模板
    taboos = list(relationship.taboo or []) if relationship and relationship.taboo else []
    for fact in facts:
        if fact.status == "confirmed" and fact.category == "taboo" and (fact.content or "").strip():
            taboos.append(fact.content.strip())
    is_safe, violations = perception.validate_output_text(
        f"{headline} {suggestion} {script}",
        taboos=taboos,
        tier=perception_tier,
        action=perception_action,
        high_turn_conflict=high_turn_conflict,
    )
    if not is_safe:
        logger.warning(
            "reminder output blocked event_id=%s rules=%s",
            event.id,
            ",".join(violations),
        )
        return _degraded_payload(event, days_left)

    return {
        "headline": headline,
        "suggestion": suggestion,
        "reasons": [str(item) for item in reasons][:5],
        "script": script,
        "degraded": bool(data.get("degraded", False)),
    }


def build_perception_push_plan(
    items: list[perception.PerceptionDecision],
    *,
    t2_t3_digest_threshold: int = perception.DIGEST_T2T3_THRESHOLD,
) -> dict[str, Any]:
    """统一外推打包策略（§12 #3）：T1 逐条推送 + T2/T3 超 2 条合并 1 条晨报摘要。"""
    return perception.build_push_batches(items, t2_t3_digest_threshold=t2_t3_digest_threshold)


async def upsert_reminder(session: AsyncSession, draft: ReminderDraft) -> tuple[Reminder, bool]:
    """幂等写入。返回 (记录, 是否新建)。已存在且 sent 的不重发。"""
    stmt = select(Reminder).where(
        Reminder.event_id == draft.event_id,
        Reminder.remind_on == draft.remind_on,
        Reminder.level == draft.level,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        if existing.status == "failed":
            existing.payload = draft.payload
            existing.status = "pending"
            session.add(existing)
            await session.commit()
        return existing, False

    reminder = Reminder(
        user_id=draft.user_id,
        event_id=draft.event_id,
        person_id=draft.person_id,
        remind_on=draft.remind_on,
        level=draft.level,
        payload=draft.payload,
        status="pending",
    )
    session.add(reminder)
    try:
        await session.commit()
    except IntegrityError:
        # 并发下两个任务同时写，靠唯一约束兜住
        await session.rollback()
        existing = (await session.execute(stmt)).scalar_one()
        return existing, False
    return reminder, True


async def scan_due_events(session: AsyncSession, today: date) -> list[ReminderDraft]:
    """扫未来 7 天内该提醒的事件，生成草稿。"""
    horizon = today + timedelta(days=SCAN_DAYS)
    # D-16（P0 红线）：只有已确认的事件才生成提醒。pending 是 AI 抽出来还没人看过的，
    # 抽错一个生日就等于给用户发一条假提醒。
    stmt = (
        select(Event)
        .outerjoin(Person, Person.id == Event.person_id)
        .where(
            Event.occurs_on.between(today, horizon),
            Event.is_done.is_(False),
            Event.status == "confirmed",
            Event.deleted_at.is_(None),
            or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
        )
    )
    events = list((await session.execute(stmt)).scalars().all())
    person_ids = {event.person_id for event in events if event.person_id is not None}
    circles_by_person: dict[int, str] = {}
    if person_ids:
        circle_rows = (
            await session.execute(
                select(Relationship.person_id, Relationship.circle).where(
                    Relationship.person_id.in_(person_ids)
                )
            )
        ).all()
        circles_by_person = {pid: circle for pid, circle in circle_rows}

    drafts: list[ReminderDraft] = []
    for event in events:
        days_left = (event.occurs_on - today).days
        if not _hits(event.type, days_left):
            continue
        if event.type in {"birthday", "payment_due", "custom"} and event.person_id is None:
            continue
        if (
            event.person_id is not None
            and circles_by_person.get(event.person_id) == "pool"
            and event.type not in POOL_ALLOWED_EVENT_TYPES
        ):
            continue

        level = _level_name(days_left)
        if event.person_id is None:
            payload = _degraded_payload(event, days_left)
        else:
            payload = await generate_content(session, event, event.person_id, level, days_left)

        drafts.append(
            ReminderDraft(
                user_id=event.user_id,
                event_id=event.id or 0,
                person_id=event.person_id,
                remind_on=today,
                level=level,
                payload=payload,
            )
        )
    return drafts


async def send(session: AsyncSession, reminder: Reminder) -> bool:
    """按通道发送。失败只改状态，不抛。

    失败时**不写 failed**，留在 pending 并记下原因。
    原因很实在：今日页只显示发出去了的提醒，写成 failed 就等于
    「没配推送通道的用户，什么提醒都看不到」——既不推送也不显示，
    比不提醒更糟：用户以为没事，其实生日就在明天。
    pending + last_error 的语义是「内容备好了，只是没发出去」，
    今天页照常显示，用户还能一键转成待办。
    """
    payload = reminder.payload or {}
    message = notify.render(payload, fallback_title="今天有件事")

    # 先看有没有通道，好给出准确原因（"没配"和"配了但发送失败"是两回事，
    # 用户要做的事也不一样：前者去设置，后者查 token 是否过期）
    channels = await notify.effective_channels(session, reminder.user_id)
    if not channels:
        reminder.status = "pending"
        reminder.channel = None
        reminder.last_error = "没有配置推送通道，内容已存下但没发出去"
        session.add(reminder)
        await session.commit()
        return False

    try:
        channel = await notify.push(session, reminder.user_id, message)
    except Exception as exc:  # noqa: BLE001 — 发送失败不能让整批提醒作废
        # 只记异常类型，不记 str(exc) / 堆栈：SQLAlchemy 异常的文本里带
        # `[parameters: (...)]`，那是人名、事实内容与金额（隐私红线 §14.3）。
        logger.warning("push raised reminder_id=%s error_type=%s", reminder.id, type(exc).__name__)
        reminder.status = "pending"
        reminder.last_error = f"发送出错：{type(exc).__name__}"
        session.add(reminder)
        await session.commit()
        return False

    if channel is None:
        reminder.status = "pending"
        reminder.channel = None
        reminder.last_error = "所有通道都发送失败，检查 webhook / token 是否还有效"
        session.add(reminder)
        await session.commit()
        return False

    reminder.status = "sent"
    reminder.channel = channel
    reminder.sent_at = datetime.now(UTC)
    reminder.last_error = None
    session.add(reminder)
    await session.commit()
    return True


async def run_daily(session: AsyncSession, today: date | None = None) -> ScanResult:
    """每日任务主体：扫事件 → 写提醒 → 发送。重跑不会重复发。"""
    # 业务日期用业务时区：容器 TZ 是 UTC，北京时间 0–8 点用 UTC 日期会算成昨天，
    # T-0 提醒会提前一天发出去
    reference = today or local_today()
    result = ScanResult()

    for draft in await scan_due_events(session, reference):
        try:
            reminder, created = await upsert_reminder(session, draft)
            if created:
                result.created += 1
            if reminder.status == "sent":
                continue
            if await send(session, reminder):
                result.sent += 1
            else:
                result.failed += 1
        except Exception as exc:  # noqa: BLE001 — 单条失败不能带崩其他人的提醒
            # 不记 str(exc) / 堆栈：数据库异常的文本里带参数（人名、事实、金额），见 §14.3。
            logger.warning(
                "reminder failed event_id=%s error_type=%s", draft.event_id, type(exc).__name__
            )
            # 事务已经 aborted，不回滚的话这个用户剩下的提醒会连续报
            # "current transaction is aborted"，整批连坐失败（2026-12-07，R2-03）。
            await session.rollback()
            result.failed += 1
    return result


async def to_todo(session: AsyncSession, *, reminder_id: int, user_id: int) -> Todo:
    """提醒转待办。重复转返回 409。

    允许 pending：没发出去不代表这件事不用做。用户恰恰是在
    「没收到推送、在今日页看到这条」的场景下才想把它变待办。
    """
    reminder = await session.get(Reminder, reminder_id)
    if reminder is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条提醒", status_code=404)
    if reminder.status not in {"sent", "clicked", "pending"}:
        raise AppError(ErrorCode.INVALID_STATE, "这条提醒状态不对，不能转待办", status_code=400)

    existing = (
        await session.execute(
            select(Todo).where(Todo.source == "reminder", Todo.source_id == reminder_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            "这条提醒已经转过待办了",
            status_code=409,
            detail={"todo_id": existing.id},
        )

    payload = reminder.payload or {}
    policy = "once" if reminder.remind_on is not None else "none"
    offsets = [0] if reminder.remind_on is not None else []
    todo = Todo(
        user_id=user_id,
        person_id=reminder.person_id,
        title=str(payload.get("headline") or "处理一条提醒"),
        detail=str(payload.get("suggestion") or ""),
        source="reminder",
        source_id=reminder_id,
        ai_reason="；".join(str(item) for item in (payload.get("reasons") or [])) or None,
        due_date=reminder.remind_on,
        remind_policy=policy,
        remind_offsets=offsets,
        status="open",
    )
    session.add(todo)
    await session.flush()
    # B-05：提醒转出的待办同步生成 todo_reminders 计划，避免调度器漏推
    from app.services import todo as todo_service

    await todo_service._replace_plans(session, todo, policy, offsets)
    await session.commit()
    return todo


async def mark_done(session: AsyncSession, reminder_id: int) -> Reminder:
    """把一条提醒标记成已处理（今日页勾掉它）。

    语义上等于"用户点过了"：status 从 sent 变 clicked，之后不再出现在今日页。
    重复勾不报错（幂等），免得手机网络慢时连点两下报 400。
    """
    reminder = await session.get(Reminder, reminder_id)
    if reminder is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条提醒", status_code=404)
    if reminder.status == "clicked":
        return reminder
    if reminder.status not in {"sent", "pending"}:
        raise AppError(
            ErrorCode.INVALID_STATE,
            "这条提醒当前状态不能标记完成",
            status_code=400,
            detail={"status": reminder.status},
        )
    reminder.status = "clicked"
    session.add(reminder)
    await session.commit()
    return reminder


async def regenerate(session: AsyncSession, reminder_id: int) -> Reminder:
    """换一个建议：重跑生成，覆盖 payload。"""
    reminder = await session.get(Reminder, reminder_id)
    if reminder is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条提醒", status_code=404)

    event = await session.get(Event, reminder.event_id)
    if event is None or event.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "这条提醒对应的事件已删除", status_code=404)

    days_left = max((event.occurs_on - local_today()).days, 0)
    if event.person_id is None:
        payload = _degraded_payload(event, days_left)
    else:
        payload = await generate_content(session, event, event.person_id, reminder.level, days_left)
    reminder.payload = payload
    session.add(reminder)
    await session.commit()
    return reminder


async def list_reminders(session: AsyncSession, limit: int = 20) -> list[Reminder]:
    """提醒历史，新的在前。"""
    stmt = (
        select(Reminder)
        .join(Event, Event.id == Reminder.event_id)
        .outerjoin(Person, Person.id == Event.person_id)
        .where(
            Event.deleted_at.is_(None),
            or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
        )
        .order_by(Reminder.created_at.desc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())
