"""v1.1.7 回收站（30 天软删除）、示例工作区与月度简报路由。

挂载于 /api 下：
  · GET    /api/trash
  · POST   /api/trash/{entity_type}/{entity_id}
  · POST   /api/trash/{entity_type}/{entity_id}/restore
  · POST   /api/workspace/sample/load
  · GET    /api/workspace/sample/preview-clear
  · DELETE /api/workspace/sample
  · GET    /api/workspace/monthly-summary
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import trash_sample as trash_sample_service

router = APIRouter(tags=["trash-sample"])

EntityType = Literal["person", "fact", "event", "todo", "product", "ledger"]


class TrashItemOut(BaseModel):
    entity_type: EntityType
    entity_id: int
    title: str
    subtitle: str | None = None
    is_sample: bool
    deleted_at: datetime
    expires_at: datetime
    days_remaining: int


class TrashListOut(BaseModel):
    items: list[TrashItemOut]
    total: int
    retention_days: int


class RestoredItemOut(BaseModel):
    entity_type: EntityType
    entity_id: int
    title: str
    restored_at: datetime


class SampleCountsOut(BaseModel):
    persons: int
    facts: int
    events: int
    todos: int
    products: int
    ledger: int


class SampleLoadOut(BaseModel):
    already_loaded: bool
    counts: SampleCountsOut
    total: int


class SamplePreviewOut(BaseModel):
    has_sample: bool
    counts: SampleCountsOut
    total: int


class SampleClearOut(BaseModel):
    deleted: SampleCountsOut
    total: int


class MonthlySummaryOut(BaseModel):
    month: str
    persons_maintained: int
    facts_recorded: int
    followups_completed: int
    reminders_acted_on: int
    ledger_entries: int
    note: str


def _trash_item_out(item: trash_sample_service.TrashItem) -> TrashItemOut:
    return TrashItemOut(
        entity_type=item.entity_type,  # type: ignore[arg-type]
        entity_id=item.entity_id,
        title=item.title,
        subtitle=item.subtitle,
        is_sample=item.is_sample,
        deleted_at=item.deleted_at,
        expires_at=item.expires_at,
        days_remaining=item.days_remaining,
    )


def _counts_out(counts: trash_sample_service.SampleCounts) -> SampleCountsOut:
    return SampleCountsOut(**counts.as_dict())


@router.get("/trash", response_model=DataResponse[TrashListOut], summary="查看 30 天回收站列表")
async def list_trash(
    session: Annotated[AsyncSession, Depends(get_session)],
    entity_type: Annotated[EntityType | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> dict[str, Any]:
    """列出当前用户回收站中的软删除记录。"""
    items = await trash_sample_service.list_trash(session, entity_type=entity_type, limit=limit)
    total = await trash_sample_service.count_trash(session, entity_type=entity_type)
    out = TrashListOut(
        items=[_trash_item_out(i) for i in items],
        total=total,
        retention_days=trash_sample_service.TRASH_RETENTION_DAYS,
    )
    return ok(out)


@router.post(
    "/trash/{entity_type}/{entity_id}",
    response_model=DataResponse[TrashItemOut],
    summary="软删除记录移入 30 天回收站",
    dependencies=[Depends(require_csrf)],
)
async def soft_delete_to_trash(
    entity_type: Annotated[EntityType, Path()],
    entity_id: Annotated[int, Path(ge=1)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """软删除一条核心记录并移入回收站（30 天内可一键恢复）。"""
    item = await trash_sample_service.soft_delete_entity(session, entity_type, entity_id)
    return ok(_trash_item_out(item))


@router.post(
    "/trash/{entity_type}/{entity_id}/restore",
    response_model=DataResponse[RestoredItemOut],
    summary="从回收站一键恢复记录",
    dependencies=[Depends(require_csrf)],
)
async def restore_from_trash(
    entity_type: Annotated[EntityType, Path()],
    entity_id: Annotated[int, Path(ge=1)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """将回收站中的软删除记录恢复原位（同时用于 5 秒撤销 Toast）。"""
    restored = await trash_sample_service.restore_trash_item(session, entity_type, entity_id)
    return ok(
        RestoredItemOut(
            entity_type=restored.entity_type,  # type: ignore[arg-type]
            entity_id=restored.entity_id,
            title=restored.title,
            restored_at=restored.restored_at,
        )
    )


@router.post(
    "/workspace/sample/load",
    response_model=DataResponse[SampleLoadOut],
    summary="一键加载隔离示例工作区",
    dependencies=[Depends(require_csrf)],
)
async def load_sample_workspace(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """注入 3 位示例联系人与 5 件示例产品等体验数据，全部标记 is_sample=true。"""
    result = await trash_sample_service.load_sample_workspace(session, user.id)
    return ok(
        SampleLoadOut(
            already_loaded=result.already_loaded,
            counts=_counts_out(result.counts),
            total=result.total,
        )
    )


@router.get(
    "/workspace/sample/preview-clear",
    response_model=DataResponse[SamplePreviewOut],
    summary="清空示例数据前的分表数量预览",
)
async def preview_clear_sample(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """返回即将被清空的 is_sample=true 分表条数，不含任何真实数据。"""
    preview = await trash_sample_service.preview_clear_sample(session)
    return ok(
        SamplePreviewOut(
            has_sample=preview.has_sample,
            counts=_counts_out(preview.counts),
            total=preview.total,
        )
    )


@router.delete(
    "/workspace/sample",
    response_model=DataResponse[SampleClearOut],
    summary="清空示例工作区（绝不触碰真实数据）",
    dependencies=[Depends(require_csrf)],
)
async def clear_sample_workspace(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """仅删除 is_sample=true 的示例记录，100% 保留用户真实数据。"""
    cleared = await trash_sample_service.clear_sample_workspace(session)
    return ok(SampleClearOut(deleted=_counts_out(cleared.deleted), total=cleared.total))


@router.get(
    "/workspace/monthly-summary",
    response_model=DataResponse[MonthlySummaryOut],
    summary="获取克制的月度关系维护简报",
)
async def get_monthly_summary(
    session: Annotated[AsyncSession, Depends(get_session)],
    month: Annotated[str | None, Query(description="月份 YYYY-MM，默认当月")] = None,
) -> dict[str, Any]:
    """返回当月或指定月份的关系维护计数简报（自动排除示例与回收站数据）。"""
    summary = await trash_sample_service.get_monthly_summary(session, month=month)
    return ok(
        MonthlySummaryOut(
            month=summary.month,
            persons_maintained=summary.persons_maintained,
            facts_recorded=summary.facts_recorded,
            followups_completed=summary.followups_completed,
            reminders_acted_on=summary.reminders_acted_on,
            ledger_entries=summary.ledger_entries,
            note=summary.note,
        )
    )
