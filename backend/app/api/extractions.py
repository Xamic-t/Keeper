"""抽取批次明细与一键撤销路由（v1.1.0 模块 1）。

路由仅做参数接收与服务调用，每个路由函数 ≤ 30 行。
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import confirm as confirm_service

router = APIRouter(prefix="/extractions", tags=["extractions"])


@router.get(
    "/{log_id}",
    response_model=DataResponse[dict],
    summary="查看单次抽取批次明细",
)
async def get_extraction(
    log_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """返回本次抽取自动落库的 facts/events/ledgers 与新增 persona_tags 明细。"""
    return ok(await confirm_service.get_extraction_detail(session, log_id))


@router.post(
    "/{log_id}/revoke",
    response_model=DataResponse[dict],
    summary="一键整批撤销抽取结果",
    dependencies=[Depends(require_csrf)],
)
async def revoke_extraction(
    log_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """将本批全部自动写入的 facts/events/ledger 置为 revoked 并回滚新增 persona_tags。"""
    return ok(await confirm_service.revoke_extraction_batch(session, log_id, user.id))
