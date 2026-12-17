"""确认队列路由：列表 / 确认 / 驳回 / 改归属 / 批量。

对应文档：specs/05-confirm.md 5.6
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.services import confirm as confirm_service

router = APIRouter(prefix="/confirmations", tags=["confirmations"])

# 批量确认单次上限。前端按 50 分片，这里留 4 倍余量给脚本和重试。
BATCH_LIMIT = 200


class ConfirmationItemOut(BaseModel):
    id: int
    content: str
    category: str
    confidence: float
    evidence: str | None = None
    raw_input_id: int | None = None
    thumb_url: str | None = Field(default=None, description="有原图时给缩略图地址")
    kind: str = "fact"
    layer: str | None = Field(default=None, description="事实分层（meta/behavior/attitude）")
    conflicts_with_fact_id: int | None = Field(
        default=None, description="若可能更新已有已确认事实，指向旧事实 ID"
    )
    conflicts_with_content: str | None = Field(
        default=None, description="可能被更新的旧事实正文"
    )
    extra: dict[str, Any] | None = Field(
        default=None, description="事件 / 往来的结构化细节（D-16）"
    )
    created_at: datetime


class ConfirmationGroupOut(BaseModel):
    person_id: int | None = None
    nickname: str
    person_status: str | None = None
    person_circle: str | None = None
    items: list[ConfirmationItemOut]


class ConfirmPersonIn(BaseModel):
    circle: Literal["core", "pool"] | None = None


class MergePersonIn(BaseModel):
    target_person_id: int = Field(ge=1)


class ConfirmEventIn(BaseModel):
    occurs_on: date | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)


class ConfirmLedgerIn(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, le=100_000_000)
    note: str | None = Field(default=None, max_length=500)


class ConfirmFactIn(BaseModel):
    replace_conflict: bool = False


class ConfirmResultOut(BaseModel):
    fact_id: int
    status: str
    cascaded: dict[str, Any]


class BatchIn(BaseModel):
    # 上限不写在 Field 里：Pydantic 的 422 只说"list 太长"，用户看不懂也不知道怎么办。
    # 放到 handler 里判，能返回中文 + 400，前端可以直接把话弹给用户。
    fact_ids: list[int] = Field(min_length=1)


class BatchOut(BaseModel):
    confirmed: int
    skipped: int
    skipped_ids: list[int]


class ReassignIn(BaseModel):
    person_id: int | None = None
    content: str | None = Field(default=None, min_length=1, max_length=2000)
    category: (
        Literal["permanent", "taboo", "structure", "preference", "situation", "mood"] | None
    ) = None
    layer: Literal["meta", "behavior", "attitude"] | None = None


def _group_out(group: Any) -> ConfirmationGroupOut:
    """把 service 的分组映射成响应模型（v3.8：路由函数不许超 30 行）。"""
    return ConfirmationGroupOut(
        person_id=group.person_id,
        nickname=group.nickname,
        person_status=group.person_status,
        person_circle=group.person_circle,
        items=[
            ConfirmationItemOut(
                id=item.id,
                content=item.content,
                category=item.category,
                confidence=item.confidence,
                evidence=item.evidence,
                raw_input_id=item.raw_input_id,
                thumb_url=_thumb(item.raw_input_id) if item.has_image else None,
                kind=item.kind,
                layer=item.layer,
                conflicts_with_fact_id=item.conflicts_with_fact_id,
                conflicts_with_content=item.conflicts_with_content,
                extra=item.extra,
                created_at=item.created_at,
            )
            for item in group.items
        ],
    )


def _thumb(raw_input_id: int | None) -> str | None:
    return f"/api/raw-inputs/{raw_input_id}/file" if raw_input_id else None


@router.get("", response_model=DataResponse[list[ConfirmationGroupOut]], summary="待确认列表")
async def list_confirmations(
    session: Annotated[AsyncSession, Depends(get_session)],
    raw_input_id: Annotated[
        int | None,
        Query(ge=1, description="只看某条材料抽出来的东西（v3.8 · docs/50 F2）"),
    ] = None,
    circle: Annotated[
        Literal["core", "pool"] | None,
        Query(description="按圈层筛选（Batch M1：core / pool）"),
    ] = None,
) -> dict[str, Any]:
    """按人分组返回待确认条目，每条带出处（evidence + 原图地址）。"""
    groups = await confirm_service.list_confirmations(
        session, raw_input_id=raw_input_id, circle=circle
    )
    return ok([_group_out(group) for group in groups])



@router.post(
    "/persons/{person_id}/confirm",
    response_model=DataResponse[ConfirmResultOut],
    summary="确认一个 AI 抽出来的新人",
    dependencies=[Depends(require_csrf)],
)
async def confirm_person(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: Annotated[ConfirmPersonIn | None, Body()] = None,
) -> dict[str, Any]:
    """D-11：确认前这个人不进人列表 / 档案 / 助理找人结果；可一键选落入核心圈/泛客池。"""
    result = await confirm_service.confirm_person(
        session, person_id, circle=payload.circle if payload else None
    )
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/persons/{person_id}/merge",
    response_model=DataResponse[ConfirmResultOut],
    summary="把待确认新人合并到已有联系人",
    dependencies=[Depends(require_csrf)],
)
async def merge_person(
    person_id: int,
    payload: MergePersonIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """把 AI 抽出来的新人合并进已有联系人：迁移材料/事实/事件/往来并追加别名。"""
    result = await confirm_service.merge_pending_person(
        session, person_id, payload.target_person_id
    )
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/persons/{person_id}/reject",
    response_model=DataResponse[ConfirmResultOut],
    summary="驳回一个 AI 抽出来的新人",
    dependencies=[Depends(require_csrf)],
)
async def reject_person(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """驳回 = 删掉这个 pending 人，挂在他名下的 pending 事实/事件/往来级联删除。"""
    result = await confirm_service.reject_person(session, person_id)
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/events/{event_id}/confirm",
    response_model=DataResponse[ConfirmResultOut],
    summary="确认一条抽取出的事件",
    dependencies=[Depends(require_csrf)],
)
async def confirm_event(
    event_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: Annotated[ConfirmEventIn | None, Body()] = None,
) -> dict[str, Any]:
    """D-16：确认后事件才参与提醒 / 日历 / 今日清单；支持确认前行内微调日期/标题。"""
    result = await confirm_service.confirm_event(
        session,
        event_id,
        occurs_on=payload.occurs_on if payload else None,
        title=payload.title if payload else None,
    )
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/events/{event_id}/reject",
    response_model=DataResponse[ConfirmResultOut],
    summary="驳回一条抽取出的事件",
    dependencies=[Depends(require_csrf)],
)
async def reject_event(
    event_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    result = await confirm_service.reject_event(session, event_id)
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/ledger/{ledger_id}/confirm",
    response_model=DataResponse[ConfirmResultOut],
    summary="确认一笔抽取出的往来",
    dependencies=[Depends(require_csrf)],
)
async def confirm_ledger(
    ledger_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: Annotated[ConfirmLedgerIn | None, Body()] = None,
) -> dict[str, Any]:
    """D-16：确认后重算累计，并把结款事件同步成已确认；支持确认前行内微调金额/备注。"""
    result = await confirm_service.confirm_ledger(
        session,
        ledger_id,
        amount=payload.amount if payload else None,
        note=payload.note if payload else None,
    )
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/ledger/{ledger_id}/reject",
    response_model=DataResponse[ConfirmResultOut],
    summary="驳回一笔抽取出的往来",
    dependencies=[Depends(require_csrf)],
)
async def reject_ledger(
    ledger_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    result = await confirm_service.reject_ledger(session, ledger_id)
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/{fact_id}/confirm",
    response_model=DataResponse[ConfirmResultOut],
    summary="确认一条",
    dependencies=[Depends(require_csrf)],
)
async def confirm(
    fact_id: int,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: Annotated[ConfirmFactIn | None, Body()] = None,
) -> dict[str, Any]:
    """确认并级联：派生标签 → 重算累计 → 标记综述过期。可选一键替换冲突旧事实。"""
    result = await confirm_service.confirm_fact(
        session,
        fact_id,
        user.id,
        replace_conflict=bool(payload.replace_conflict) if payload else False,
    )
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/{fact_id}/reject",
    response_model=DataResponse[ConfirmResultOut],
    summary="驳回一条",
    dependencies=[Depends(require_csrf)],
)
async def reject(
    fact_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """驳回：数据保留（用来改进抽取），档案页不展示。"""
    result = await confirm_service.reject_fact(session, fact_id)
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.patch(
    "/{fact_id}",
    response_model=DataResponse[ConfirmResultOut],
    summary="改内容/改归属后确认",
    dependencies=[Depends(require_csrf)],
)
async def reassign(
    fact_id: int,
    payload: ReassignIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """改归属或改内容，然后直接确认。改归属会重新派生标签。"""
    result = await confirm_service.reassign_fact(
        session,
        fact_id,
        user.id,
        person_id=payload.person_id,
        content=payload.content,
        category=payload.category,
        layer=payload.layer,
    )
    return ok(
        ConfirmResultOut(fact_id=result.fact_id, status=result.status, cascaded=result.cascaded)
    )


@router.post(
    "/batch",
    response_model=DataResponse[BatchOut],
    status_code=status.HTTP_200_OK,
    summary="批量确认",
    dependencies=[Depends(require_csrf)],
)
async def batch(
    payload: BatchIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """一次确认多条。不是 pending 的跳过，不整体失败。

    单次上限 200：一个事务里改太多行会拖长锁持有时间，也让失败回滚代价变大。
    超过时给明确提示，而不是让界面收到 422 之后没话可说。
    """
    if len(payload.fact_ids) > BATCH_LIMIT:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"一次最多确认 {BATCH_LIMIT} 条，请分批提交",
            status_code=400,
        )
    result = await confirm_service.batch_confirm(session, payload.fact_ids, user.id)
    return ok(
        BatchOut(confirmed=result.confirmed, skipped=result.skipped, skipped_ids=result.skipped_ids)
    )
