"""人设标签（v3.8，`docs/50` C1/C2/D4/D6/D9）。

对应文档：`docs/06` §5.8.1、`ARCHITECTURE` v3.8 §23.11

三条规则：
  ① 人工维护：模型不写这张表，只有用户在档案页点「加标签」或事件「设为标签」才写
  ② 上限 20：标签是"一眼看懂的画像"，不是标签云
  ③ 同一个人的同一个标签只存一条（靠 UNIQUE 约束，不靠先查后插）
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.person import Person
from app.models.person_tag import TAG_CATEGORIES, PersonTag

logger = logging.getLogger(__name__)

MAX_TAGS_PER_PERSON = 20
MAX_LABEL_LENGTH = 30


async def list_tags(session: AsyncSession, person_id: int) -> list[PersonTag]:
    """某人的人设标签：置顶的在前，其余按创建时间。"""
    return list(
        (
            await session.execute(
                select(PersonTag)
                .where(PersonTag.person_id == person_id)
                .order_by(PersonTag.is_pinned.desc(), PersonTag.created_at, PersonTag.id)
            )
        )
        .scalars()
        .all()
    )


async def tags_of_many(
    session: AsyncSession, person_ids: list[int]
) -> dict[int, list[PersonTag]]:
    """批量取（列表页用），一次查询不循环查。"""
    if not person_ids:
        return {}
    rows = (
        await session.execute(
            select(PersonTag)
            .where(PersonTag.person_id.in_(person_ids))
            .order_by(PersonTag.is_pinned.desc(), PersonTag.created_at, PersonTag.id)
        )
    ).scalars().all()
    grouped: dict[int, list[PersonTag]] = {}
    for row in rows:
        grouped.setdefault(row.person_id, []).append(row)
    return grouped


async def create_tag(
    session: AsyncSession,
    user_id: int,
    person_id: int,
    *,
    label: str,
    category: str = "custom",
    is_pinned: bool = False,
) -> PersonTag:
    """新增一条人设标签。重复的报 409（前端提示「已经有一个了」）。"""
    if await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    text = (label or "").strip()
    if not text:
        raise AppError(ErrorCode.VALIDATION_ERROR, "标签不能空着", status_code=400)
    if len(text) > MAX_LABEL_LENGTH:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"标签最多 {MAX_LABEL_LENGTH} 个字",
            status_code=400,
        )
    if category not in TAG_CATEGORIES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "标签分类不合法", status_code=400)

    total = (
        await session.execute(
            select(func.count()).select_from(PersonTag).where(PersonTag.person_id == person_id)
        )
    ).scalar_one()
    if total >= MAX_TAGS_PER_PERSON:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"一个人最多 {MAX_TAGS_PER_PERSON} 个标签",
            status_code=400,
        )

    existing = (
        await session.execute(
            select(PersonTag).where(PersonTag.person_id == person_id, PersonTag.label == text)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            ErrorCode.CONFLICT, "已经有这个标签了", status_code=409, detail={"tag_id": existing.id}
        )

    tag = PersonTag(
        user_id=user_id,
        person_id=person_id,
        label=text,
        category=category,
        is_pinned=is_pinned,
    )
    session.add(tag)
    await session.commit()
    return tag


async def update_tag(
    session: AsyncSession, person_id: int, tag_id: int, changes: dict[str, object]
) -> PersonTag:
    """改文字 / 分类 / 置顶。标签必须属于这个人（否则 404，不泄露存在性）。"""
    tag = await _get(session, person_id, tag_id)

    if "label" in changes:
        text = str(changes["label"] or "").strip()
        if not text:
            raise AppError(ErrorCode.VALIDATION_ERROR, "标签不能空着", status_code=400)
        if len(text) > MAX_LABEL_LENGTH:
            raise AppError(
                ErrorCode.VALIDATION_ERROR, f"标签最多 {MAX_LABEL_LENGTH} 个字", status_code=400
            )
        tag.label = text
    if "category" in changes:
        category = str(changes["category"] or "")
        if category not in TAG_CATEGORIES:
            raise AppError(ErrorCode.VALIDATION_ERROR, "标签分类不合法", status_code=400)
        tag.category = category
    if "is_pinned" in changes:
        tag.is_pinned = bool(changes["is_pinned"])

    session.add(tag)
    await session.commit()
    return tag


async def delete_tag(session: AsyncSession, person_id: int, tag_id: int) -> None:
    """删一条人设标签。"""
    tag = await _get(session, person_id, tag_id)
    await session.delete(tag)
    await session.commit()


async def _get(session: AsyncSession, person_id: int, tag_id: int) -> PersonTag:
    tag = (
        await session.execute(
            select(PersonTag).where(PersonTag.id == tag_id, PersonTag.person_id == person_id)
        )
    ).scalar_one_or_none()
    if tag is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个标签", status_code=404)
    return tag
