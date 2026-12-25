"""事实 / 标签的业务规则。API 层只调这里，不直接碰数据库。"""

import logging
from datetime import UTC, date, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact, Tag
from app.models.input import RawInput
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import confirm as confirm_service
from app.services import preference_inference as pref_service
from app.services import profile as profile_service
from app.services import rag

logger = logging.getLogger(__name__)


async def create_manual_fact(
    session: AsyncSession,
    *,
    user_id: int,
    person_id: int,
    content: str,
    category: str,
    layer: str | None = None,
) -> Fact:
    """手填一条事实（D-30）。人填的=人已确认，直接 confirmed。"""
    person = await session.get(Person, person_id)
    if person is None or person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    fact = Fact(
        user_id=user_id,
        person_id=person_id,
        content=content.strip(),
        category=category,
        half_life_days=profile_service.HALF_LIFE.get(category),
        weight=1.0,
        confidence=1.0,
        source_type="manual",
        status="confirmed",
        layer=layer,
        captured_by="manual",
        captured_at=datetime.now(UTC) if layer == "attitude" else None,
        last_confirmed_at=datetime.now(UTC),
    )
    session.add(fact)
    await session.flush()
    # B-08：手填事实直接 confirmed，必须同步重算派生标签并标综述过期
    await profile_service.rebuild_tags(session, person_id=person_id, user_id=user_id)
    person.summary_stale = True
    session.add(person)
    await session.commit()

    try:
        await rag.index_fact(session, fact)
    except Exception as exc:  # noqa: BLE001 - 索引失败不许拖垮手填事实
        logger.warning("index manual fact failed fact_id=%s error=%s", fact.id, type(exc).__name__)
    await profile_service.schedule_summary_refresh(user_id, person_id)
    if category == "preference":
        await pref_service.schedule_preference_refresh(user_id, person_id)
    return fact


async def update_fact(
    session: AsyncSession,
    fact_id: int,
    *,
    content: str | None = None,
    category: str | None = None,
    weight: float | None = None,
    layer: str | None = None,
    scene_role: str | None = None,
    ends_at: date | None = None,
    ends_at_set: bool = False,
) -> Fact:
    """改事实内容/类别/权重/分层/感知子角色/结束日，并向 extraction_logs.user_edits 记纠偏。"""
    fact = await session.get(Fact, fact_id)
    if fact is None or fact.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条事实", status_code=404)
    if fact.status == "revoked":
        raise AppError(ErrorCode.INVALID_STATE, "已撤销的事实不能编辑", status_code=400)
    if category is not None and fact.status == "confirmed":
        raise AppError(ErrorCode.INVALID_STATE, "已确认的事实不能改类别，请先撤销", status_code=400)

    before = {
        "status": fact.status,
        "category": fact.category,
        "layer": fact.layer,
        "scene_role": fact.scene_role,
        "ends_at": fact.ends_at,
        "weight": fact.weight,
    }
    changed_fields: list[str] = []
    content_changed = content is not None and content != fact.content
    if content is not None:
        if content != fact.content:
            changed_fields.append("content")
        fact.content = content
    if category is not None:
        if category != fact.category:
            changed_fields.append("category")
        fact.category = category
    if weight is not None:
        if weight != fact.weight:
            changed_fields.append("weight")
        fact.weight = weight
    if layer is not None and layer != fact.layer:
        changed_fields.append("layer")
        fact.layer = layer
    if scene_role is not None and scene_role != fact.scene_role:
        changed_fields.append("scene_role")
        fact.scene_role = scene_role
    if ends_at_set and ends_at != fact.ends_at:
        changed_fields.append("ends_at")
        fact.ends_at = ends_at
    session.add(fact)

    if content_changed:
        # 检索索引与综述都吃内容：改了内容不重算的话，RAG 会继续拿旧内容当依据，
        # 综述也不会重写（2026-12-07，R1-44）；同步重算派生标签（B-08）。
        person = await session.get(Person, fact.person_id)
        if person is not None:
            person.summary_stale = True
            session.add(person)
        if fact.status == "confirmed":
            await profile_service.rebuild_tags(
                session, person_id=fact.person_id, user_id=fact.user_id
            )

    if changed_fields and (
        fact.extraction_log_id is not None
        or (fact.source_type in ("screenshot", "text") and fact.source_id is not None)
    ):
        raw_id = fact.source_id if fact.source_type in ("screenshot", "text") else None
        await confirm_service.record_entity_edit_feedback(
            session,
            extraction_log_id=fact.extraction_log_id,
            raw_input_id=raw_id,
            action="edit",
            entity_type="fact",
            entity_id=fact_id,
            before=before,
            after={
                "status": fact.status,
                "category": fact.category,
                "layer": fact.layer,
                "scene_role": fact.scene_role,
                "ends_at": fact.ends_at,
                "weight": fact.weight,
                "changed_fields": changed_fields,
            },
            category=fact.category,
        )

    await session.commit()

    if content_changed:
        profile_service.mark_summary_dirty(fact.user_id, fact.person_id)
        try:
            await rag.index_fact(session, fact)
        except Exception as exc:  # noqa: BLE001 - 索引失败不许拖垮改事实
            logger.warning("reindex fact failed fact_id=%s error=%s", fact_id, type(exc).__name__)
    return fact


async def delete_fact(session: AsyncSession, fact_id: int) -> None:
    """删一条事实，连同它的检索切片一起删。

    `vector_chunks` 是按 (source_type, source_id) 多态引用的，没有外键：
    不同步删的话，已删的事实仍然会被 RAG 检索出来当依据（2026-12-07，R1-45）。
    """
    fact = await session.get(Fact, fact_id)
    if fact is None or fact.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条事实", status_code=404)
    was_confirmed = fact.status == "confirmed"
    owner_user_id = fact.user_id
    owner_person_id = fact.person_id
    await session.execute(
        delete(VectorChunk).where(
            VectorChunk.source_type == "fact", VectorChunk.source_id == fact_id
        )
    )
    await session.delete(fact)
    await session.flush()
    if was_confirmed:
        # B-08：删除已确认事实后必须重算派生标签并标综述过期
        await profile_service.rebuild_tags(
            session, person_id=owner_person_id, user_id=owner_user_id
        )
        person = await session.get(Person, owner_person_id)
        if person is not None:
            person.summary_stale = True
            session.add(person)
    await session.commit()
    if was_confirmed:
        profile_service.mark_summary_dirty(owner_user_id, owner_person_id)


async def raw_inputs_by_id(session: AsyncSession, raw_ids: set[int]) -> dict[int, RawInput]:
    """批量查出事实关联的原始材料，供档案页一键溯源原图或文字/语音转写。"""
    if not raw_ids:
        return {}
    rows = (await session.execute(select(RawInput).where(RawInput.id.in_(raw_ids)))).scalars().all()
    return {row.id: row for row in rows if row.id is not None}


async def list_tags(session: AsyncSession, *, key: str | None, person_id: int | None) -> list[Tag]:
    """未过期的标签，用于“谁喜欢茶”这类筛选。"""
    now = datetime.now(UTC)
    stmt = select(Tag).where((Tag.expires_at.is_(None)) | (Tag.expires_at > now))
    if key:
        stmt = stmt.where(Tag.key == key)
    if person_id is not None:
        stmt = stmt.where(Tag.person_id == person_id)
    stmt = stmt.order_by(Tag.created_at.desc())
    return list((await session.execute(stmt)).scalars().all())


async def rewrite_summary(session: AsyncSession, person_id: int) -> tuple[str, bool]:
    """重写综述，返回（新综述, 是否仍标记过期）。失败时保留旧综述。"""
    summary = await profile_service.rewrite_summary(session, person_id)
    person = await session.get(Person, person_id)
    stale = bool(person.summary_stale) if person else True
    return summary, stale
