"""画像：把一堆零散事实，变成"打开档案 10 秒就知道这人是谁"。

对应文档：specs/06-profile.md

三条规则：
  ① 综述给人读，150 字以内，像在描述一个人，不是罗列字段
  ② 事实会过期：权重按半衰期衰减，低于 0.5 的不进综述
  ③ 综述不能每次读都算：用 summary_stale 标记，懒生成，失败就留着旧的
"""

import asyncio
import json
import logging
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.db import get_bg_semaphore, scoped_session
from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.profile_field import ProfileField
from app.models.relationship import Relationship
from app.services import rag
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v2"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

MAX_SUMMARY_LENGTH = 150
MAX_FACTS_FOR_SUMMARY = 15
WEIGHT_THRESHOLD = 0.5

EMPTY_SUMMARY = "还没有足够信息，先投喂几张聊天截图。"

# 半衰期（天）→ 权重 = 0.5 ** (天数 / 半衰期)
HALF_LIFE: dict[str, int | None] = {
    "permanent": None,
    "taboo": 540,
    "structure": 365,
    "preference": 180,
    "situation": 60,
    "mood": 14,
}


def compute_weight(
    half_life_days: int | None, last_confirmed_at: datetime | None, *, today: date | None = None
) -> float:
    """按半衰期算一条事实现在的权重。永久事实恒为 1.0。"""
    if half_life_days is None or half_life_days <= 0:
        return 1.0
    if last_confirmed_at is None:
        return 1.0

    reference = today or datetime.now(UTC).date()
    days = (reference - last_confirmed_at.date()).days
    if days <= 0:
        return 1.0

    weight = 0.5 ** (days / half_life_days)
    return round(min(max(weight, 0.0), 1.0), 3)


async def select_facts_for_summary(session: AsyncSession, person_id: int) -> list[Fact]:
    """挑出能进综述的事实：已确认、权重够、按权重降序，最多 15 条。"""
    stmt = (
        select(Fact)
        .where(
            Fact.person_id == person_id,
            Fact.status == "confirmed",
            Fact.weight > WEIGHT_THRESHOLD,
        )
        .order_by(Fact.weight.desc(), Fact.last_confirmed_at.desc().nulls_last())
        .limit(MAX_FACTS_FOR_SUMMARY)
    )
    return list((await session.execute(stmt)).scalars().all())


def _render_prompt(
    person: Person,
    relationship: Relationship | None,
    facts: list[Fact],
    *,
    person_tags: list[str] | None = None,
    custom_profile: dict[str, Any] | None = None,
    ledger_summary: str = "",
    upcoming_events: list[str] | None = None,
) -> str:
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_summary.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.error("summary prompt missing")
        raise AppError(ErrorCode.INTERNAL_ERROR, "综述模板缺失", status_code=500) from exc

    payload = {
        "nickname": person.nickname,
        "aliases": person.aliases,
        "stage": relationship.stage if relationship else "new",
        "roles": relationship.roles if relationship else [],
        "birthday": relationship.birthday_solar.isoformat()
        if relationship and relationship.birthday_solar
        else None,
        "taboo": relationship.taboo if relationship else [],
        "person_tags": person_tags or [],
        "custom_profile": custom_profile or {},
        "ledger_summary": ledger_summary,
        "upcoming_events": upcoming_events or [],
        "facts": [{"category": fact.category, "content": fact.content} for fact in facts],
    }
    # 一次性替换，不是链式 .replace()：昵称/别名是用户可控内容，里面若含 "{taboo}"
    # 这类占位符文本，链式替换会把它当占位符再替换一次，prompt 就被污染了
    # （2026-12-07，R1-29）。
    values = {
        "nickname": person.nickname,
        "aliases": json.dumps(payload["aliases"], ensure_ascii=False),
        "stage": str(payload["stage"]),
        "roles": json.dumps(payload["roles"], ensure_ascii=False),
        "birthday": str(payload["birthday"] or ""),
        "taboo": json.dumps(payload["taboo"], ensure_ascii=False),
        "person_tags": json.dumps(payload["person_tags"], ensure_ascii=False),
        "custom_profile": json.dumps(payload["custom_profile"], ensure_ascii=False),
        "ledger_summary": json.dumps(payload["ledger_summary"], ensure_ascii=False),
        "upcoming_events": json.dumps(payload["upcoming_events"], ensure_ascii=False),
        "facts": json.dumps(payload["facts"], ensure_ascii=False, indent=2),
    }
    return re.sub(
        r"\{(nickname|aliases|stage|roles|birthday|taboo|person_tags|custom_profile|ledger_summary|upcoming_events|facts)\}",
        lambda match: values[match.group(1)],
        template,
    )


def _clean(text: str) -> str:
    """去掉 markdown 痕迹与多余空白，并截断到 150 字。"""
    cleaned = re.sub(r"[#*`>_]", "", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().strip('"“”')
    if len(cleaned) > MAX_SUMMARY_LENGTH:
        cleaned = cleaned[:MAX_SUMMARY_LENGTH].rstrip() + "…"
    return cleaned


async def rewrite_summary(session: AsyncSession, person_id: int) -> str:
    """调模型重写综述。失败保留旧综述，stale 保持 True，下次再试。"""
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    facts = await select_facts_for_summary(session, person_id)
    manual_tags = list(
        (
            await session.execute(
                select(PersonTag.label)
                .where(PersonTag.person_id == person_id)
                .order_by(PersonTag.created_at.desc())
                .limit(12)
            )
        )
        .scalars()
        .all()
    )
    active_field_rows = (
        await session.execute(
            select(ProfileField.key, ProfileField.label).where(ProfileField.is_active.is_(True))
        )
    ).all()
    raw_profile = person.profile if isinstance(person.profile, dict) else {}
    custom_profile = {
        label: raw_profile[key]
        for key, label in active_field_rows
        if key in raw_profile and raw_profile[key] not in (None, "", [])
    }
    event_rows = (
        await session.execute(
            select(Event.title, Event.occurs_on)
            .where(
                Event.person_id == person_id,
                Event.status == "confirmed",
                Event.is_done.is_(False),
            )
            .order_by(Event.occurs_on.asc())
            .limit(5)
        )
    ).all()
    upcoming_events = [f"{title}（{occurs_on.isoformat()}）" for title, occurs_on in event_rows]

    ledger_summary = ""
    if relationship is not None:
        has_in = (relationship.total_in or 0) > 0
        has_out = (relationship.total_out or 0) > 0
        if has_in and has_out:
            ledger_summary = "双方有过双向往来与礼尚往来"
        elif has_in:
            ledger_summary = "有过客户付款/采购往来"
        elif has_out:
            ledger_summary = "我方有过赠礼或回馈记录"

    if not facts and not manual_tags and not custom_profile and not upcoming_events:
        person.summary = EMPTY_SUMMARY
        person.summary_stale = False
        session.add(person)
        await session.commit()
        return EMPTY_SUMMARY

    prompt = _render_prompt(
        person,
        relationship,
        facts,
        person_tags=manual_tags,
        custom_profile=custom_profile,
        ledger_summary=ledger_summary,
        upcoming_events=upcoming_events,
    )
    try:
        reply = await vision.complete(prompt=prompt, thinking=False)
        summary = _clean(reply.raw) or EMPTY_SUMMARY
    except AppError as exc:
        # 模型不可用：不覆盖旧综述，也不把 stale 清掉
        logger.warning("summary rewrite failed person_id=%s code=%s", person_id, exc.code)
        return person.summary or ""

    person.summary = summary
    person.summary_stale = False
    session.add(person)
    await session.commit()

    # 人物综述同步进检索切片（批次 3 三条入库链路之一）；失败不影响综述落库
    try:
        await rag.index_summary(session, person)
    except Exception as exc:  # noqa: BLE001 - RAG 增强不许拖垮主流程
        logger.warning("index summary failed person_id=%s error=%s", person_id, type(exc).__name__)
    return summary


# 进行中的综述重写任务，按 (user_id, person_id) 去重：批量确认 100 条事实时不会同时打爆连接池和模型
_SUMMARY_REFRESH_TASKS: dict[tuple[int, int], asyncio.Task[None]] = {}
# 在途任务期间若有新变更（确认/修改/删除事实），记 dirty 触发一次尾部重算，
# 避免旧结果覆盖 summary_stale
_SUMMARY_REFRESH_DIRTY: set[tuple[int, int]] = set()
_MAX_SUMMARY_TAIL_RETRIES = 2


def mark_summary_dirty(user_id: int, person_id: int) -> None:
    """若有在途综述重写任务，标记为 dirty 以触发尾部重算。"""
    key = (user_id, person_id)
    existing = _SUMMARY_REFRESH_TASKS.get(key)
    if existing is not None and not existing.done():
        _SUMMARY_REFRESH_DIRTY.add(key)


async def schedule_summary_refresh(user_id: int, person_id: int) -> asyncio.Task[None] | None:
    """确认事实 / 新增往来之后**异步**重写综述（v3.8，`docs/50` D2）。

    为什么要异步：重写要调一次模型，同步等会把确认接口拖到十几秒，
    用户点「确认」的体感会从"秒回"变成"卡住"。
    失败保留旧文案（`rewrite_summary` 内部已处理），只记一条日志。

    同一 `(user_id, person_id)` 已有进行中的任务时直接复用并记 dirty 尾部重算，
    既避免批量确认耗尽连接池，也防止在途任务用旧事实把 `summary_stale` 误清掉。

    返回 task 是给测试用的：单测可以 `await` 它，生产直接丢掉引用。
    没有事件循环（脚本 / 同步上下文）时返回 None，不抛。
    """
    key = (user_id, person_id)
    existing = _SUMMARY_REFRESH_TASKS.get(key)
    if existing is not None and not existing.done():
        _SUMMARY_REFRESH_DIRTY.add(key)
        return existing

    async def _run() -> None:
        try:
            for _ in range(_MAX_SUMMARY_TAIL_RETRIES + 1):
                _SUMMARY_REFRESH_DIRTY.discard(key)
                async with get_bg_semaphore():
                    async with scoped_session(user_id) as session:
                        person = await session.get(Person, person_id)
                        if person is None:
                            return
                        # Batch M1（docs/67 §3.2）：泛客池不自动刷新综述，仅核心圈自动触发
                        rel_circle = (
                            await session.execute(
                                select(Relationship.circle).where(
                                    Relationship.person_id == person_id
                                )
                            )
                        ).scalar_one_or_none()
                        if rel_circle == "pool":
                            return
                        # 先打上 stale：前端据此显示「更新中」，成功后会被清掉
                        person.summary_stale = True
                        session.add(person)
                        await session.commit()
                        await rewrite_summary(session, person_id)
                        await session.refresh(person)
                        if person.summary_stale:
                            # 模型失败时保留 stale 等下次触发，不立刻连打多次
                            return
                if key not in _SUMMARY_REFRESH_DIRTY:
                    break
        except Exception as exc:  # noqa: BLE001 — 后台任务不许把异常抛给没人接的地方
            logger.warning(
                "summary auto refresh failed person_id=%s error=%s", person_id, type(exc).__name__
            )
        finally:
            if _SUMMARY_REFRESH_TASKS.get(key) is asyncio.current_task():
                _SUMMARY_REFRESH_TASKS.pop(key, None)
            _SUMMARY_REFRESH_DIRTY.discard(key)

    try:
        task = asyncio.create_task(_run())
    except RuntimeError:
        return None
    _SUMMARY_REFRESH_TASKS[key] = task
    return task


async def refresh_weights(session: AsyncSession) -> int:
    """每日重算所有已确认事实的权重。不改 last_confirmed_at（那会重置衰减）。"""
    stmt = select(Fact).where(Fact.status == "confirmed", Fact.half_life_days.is_not(None))
    facts = list((await session.execute(stmt)).scalars().all())

    updated = 0
    for fact in facts:
        new_weight = compute_weight(fact.half_life_days, fact.last_confirmed_at)
        if abs(new_weight - fact.weight) < 0.001:
            continue
        fact.weight = new_weight
        session.add(fact)
        updated += 1

    if updated:
        await session.commit()
    return updated


async def rebuild_tags(session: AsyncSession, *, person_id: int, user_id: int) -> int:
    """按 person_id 从**已确认**事实重算这个人的派生标签（`docs/29` D-32 A）。

    **为什么要先删再派生**：`tags` 是派生表。改归属 / 合并人之后，
    原来那个人的标签会一直挂着（来源事实已经不属于他），只增不减等于永久过期。
    所以规则是：来源事实**不在这个人的 confirmed 集合里**的标签一律删掉，再重新派生。

    返回新派生的标签条数。
    """
    from app.services.confirm import derive_tags

    stmt = select(Fact).where(Fact.person_id == person_id, Fact.status == "confirmed")
    facts = list((await session.execute(stmt)).scalars().all())
    keep_fact_ids = {fact.id for fact in facts if fact.id is not None}

    tag_rows = list(
        (await session.execute(select(Tag).where(Tag.person_id == person_id))).scalars().all()
    )
    for tag in tag_rows:
        if tag.source_fact_id is None or tag.source_fact_id not in keep_fact_ids:
            await session.delete(tag)

    created = 0
    for fact in facts:
        created += await derive_tags(session, fact, user_id)
    await session.commit()
    return created


async def facts_of(
    session: AsyncSession, person_id: int, *, include_pending: bool = False
) -> list[Fact]:
    """某人有效事实，按权重排序（默认过滤 revoked / rejected）。"""
    stmt = select(Fact).where(Fact.person_id == person_id)
    if include_pending:
        stmt = stmt.where(Fact.status.in_(("confirmed", "pending")))
    else:
        stmt = stmt.where(Fact.status == "confirmed")
    stmt = stmt.order_by(Fact.weight.desc(), Fact.created_at.desc())
    return list((await session.execute(stmt)).scalars().all())

