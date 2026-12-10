"""自定义字段定义（`docs/29` D-29 A）。

**固定字段 + 自定义属性**双层。加字段不改表，否则档案会停止更新。
三条上限由这里守（`docs/06` §14.1）：
  · 每用户 ≤ 30 个启用字段
  · 必填字段 ≤ 5
  · 停用不删除（`is_active=False`），保住历史值
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.profile_field import (
    MAX_PROFILE_FIELDS,
    MAX_REQUIRED_FIELDS,
    PROFILE_FIELD_LAYERS,
    PROFILE_FIELD_TYPES,
    SUBJECT_TYPES,
    ProfileField,
)


async def list_fields(
    session: AsyncSession, *, include_inactive: bool = False
) -> list[ProfileField]:
    stmt = select(ProfileField).order_by(ProfileField.created_at)
    if not include_inactive:
        stmt = stmt.where(ProfileField.is_active.is_(True))
    return list((await session.execute(stmt)).scalars().all())


def _validate(*, key: str, label: str, type_: str, layer: str, subject_type: str | None) -> None:
    if not key or len(key) > 50 or not key.replace("_", "").isalnum():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "字段键只能用字母 / 数字 / 下划线，最长 50",
            status_code=400,
        )
    if not label.strip():
        raise AppError(ErrorCode.VALIDATION_ERROR, "字段名不能为空", status_code=400)
    if type_ not in PROFILE_FIELD_TYPES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"字段类型只能是 {' / '.join(PROFILE_FIELD_TYPES)}",
            status_code=400,
        )
    if layer not in PROFILE_FIELD_LAYERS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"layer 只能是 {' / '.join(PROFILE_FIELD_LAYERS)}",
            status_code=400,
        )
    if subject_type is not None and subject_type not in SUBJECT_TYPES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"主体类型只能是 {' / '.join(SUBJECT_TYPES)}",
            status_code=400,
        )


async def create_field(
    session: AsyncSession,
    user_id: int,
    *,
    key: str,
    label: str,
    type_: str,
    options: list[Any] | None = None,
    layer: str = "meta",
    subject_type: str | None = None,
    required: bool = False,
) -> ProfileField:
    _validate(key=key, label=label, type_=type_, layer=layer, subject_type=subject_type)

    active = (
        await session.execute(
            select(func.count())
            .select_from(ProfileField)
            .where(ProfileField.is_active.is_(True))
        )
    ).scalar_one()
    if active >= MAX_PROFILE_FIELDS:
        raise AppError(
            ErrorCode.INVALID_STATE,
            f"自定义字段最多 {MAX_PROFILE_FIELDS} 个（停用旧字段不算删）",
            status_code=400,
        )

    if required:
        required_count = (
            await session.execute(
                select(func.count())
                .select_from(ProfileField)
                .where(
                    ProfileField.is_active.is_(True),
                    ProfileField.required.is_(True),
                )
            )
        ).scalar_one()
        if required_count >= MAX_REQUIRED_FIELDS:
            raise AppError(
                ErrorCode.INVALID_STATE,
                f"必填字段最多 {MAX_REQUIRED_FIELDS} 个（填得越多，档案越没人维护）",
                status_code=400,
            )

    exists = (
        await session.execute(select(ProfileField).where(ProfileField.key == key))
    ).scalar_one_or_none()
    if exists is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            "这个字段键已经有了",
            status_code=409,
            detail={"field": "key"},
        )

    field = ProfileField(
        user_id=user_id,
        key=key,
        label=label.strip(),
        type=type_,
        options=options or [],
        layer=layer,
        subject_type=subject_type,
        required=required,
        is_active=True,
    )
    session.add(field)
    await session.commit()
    return field


async def update_field(
    session: AsyncSession,
    field_id: int,
    *,
    label: str | None = None,
    options: list[Any] | None = None,
    required: bool | None = None,
    is_active: bool | None = None,
) -> ProfileField:
    field = await session.get(ProfileField, field_id)
    if field is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个字段", status_code=404)

    will_be_active = field.is_active if is_active is None else is_active
    will_be_required = field.required if required is None else required

    # R-08：重新启用字段时同样复核总上限（30）与必填上限（5），防止停用-重建-启用绕过配额
    if will_be_active and not field.is_active:
        active_count = (
            await session.execute(
                select(func.count())
                .select_from(ProfileField)
                .where(ProfileField.is_active.is_(True))
            )
        ).scalar_one()
        if active_count >= MAX_PROFILE_FIELDS:
            raise AppError(
                ErrorCode.INVALID_STATE,
                f"自定义字段最多 {MAX_PROFILE_FIELDS} 个，请先停用不需要的再启用",
                status_code=400,
            )

    if will_be_active and will_be_required and not (field.is_active and field.required):
        required_count = (
            await session.execute(
                select(func.count())
                .select_from(ProfileField)
                .where(
                    ProfileField.is_active.is_(True),
                    ProfileField.required.is_(True),
                )
            )
        ).scalar_one()
        if required_count >= MAX_REQUIRED_FIELDS:
            raise AppError(
                ErrorCode.INVALID_STATE,
                f"必填字段最多 {MAX_REQUIRED_FIELDS} 个",
                status_code=400,
            )

    if label is not None:
        field.label = label.strip()
    if options is not None:
        field.options = options
    if required is not None:
        field.required = required
    if is_active is not None:
        # 停用不删除：历史值留在 persons.profile 里，重新启用还能看到
        field.is_active = is_active

    session.add(field)
    await session.commit()
    return field
