"""C 端接口：脱敏 👎 Bad Case 上报 + 24h 只读协助排查自助授权（v1.1.0）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_raw_session, get_session, require_csrf
from app.services import eval_hub as eval_hub_service
from app.services import support_access as support_service

router = APIRouter(tags=["feedback-support"])


class BadCaseSubmitIn(BaseModel):
    source_channel: Literal["assistant", "extract", "recommend", "reminder"] = "assistant"
    feedback_type: Literal[
        "off_topic", "missed_profile", "hallucination", "taboo_hit", "wrong_action", "other"
    ] = "other"
    raw_input: str = Field(min_length=1, max_length=4000)
    raw_output: str = Field(default="", max_length=4000)
    note: str | None = Field(default=None, max_length=500)
    tool_trace: list[dict[str, Any]] | None = None
    prompt_version: str | None = Field(default=None, max_length=32)
    model: str | None = Field(default=None, max_length=64)


class SupportAccessEnableIn(BaseModel):
    hours: int = Field(default=24, ge=1, le=72)
    note: str | None = Field(default=None, max_length=160)


@router.post(
    "/feedback/bad-case",
    response_model=DataResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
    summary="用户主动上报脱敏 Bad Case（自动剥离实名信息 + 30 天 TTL）",
)
async def submit_bad_case(
    payload: BadCaseSubmitIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_raw_session)],
) -> dict[str, Any]:
    report = await eval_hub_service.submit_bad_case(
        session, user_id=user.id, **payload.model_dump()
    )
    return ok(
        {
            "id": report.id,
            "status": report.status,
            "expires_at": report.expires_at,
            "redacted_input": report.redacted_input,
        }
    )


@router.get(
    "/settings/support-access",
    response_model=DataResponse[dict[str, Any]],
    summary="查看当前账号 24h 只读协助排障授权状态与查阅记录",
)
async def get_support_access(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    return ok(await support_service.get_support_access_status(session, user.id))


@router.post(
    "/settings/support-access",
    response_model=DataResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
    summary="开启 24h 管理员只读协助排障授权",
)
async def enable_support_access(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: SupportAccessEnableIn | None = None,
) -> dict[str, Any]:
    hours = payload.hours if payload is not None else 24
    note = payload.note if payload is not None else None
    await support_service.enable_support_access(session, user_id=user.id, hours=hours, note=note)
    return ok(await support_service.get_support_access_status(session, user.id))


@router.delete(
    "/settings/support-access",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="立即撤销管理员只读协助排障授权",
)
async def revoke_support_access(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    revoked = await support_service.revoke_support_access(session, user_id=user.id)
    state = await support_service.get_support_access_status(session, user.id)
    return ok({"revoked_count": revoked, **state})
